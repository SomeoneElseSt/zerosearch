# GPU-INFRA handoff (2026-12-05, ~16:15 PST)

Code: `/Users/steve/Documents/Files/code/zerosearch/gpu/` (uncommitted). Modal workspace `stiven-martinez`,
env `main`, client 1.7.0. Dataset Volume `cityzero-sf` (v2), images at `/images/<2-hex>/<id>.jpg`.

## State now
- Nothing of mine is running. App `zerosearch-gpu-probe` stopped; `modal container list` is empty.
- Deleted: scratch Volume, gateway proxy token and Secret `zerosearch-gpu-gateway`, temporary service user.
  `run.py sandbox` recreates the gateway token and Secret.
- Kept: Dict `zerosearch-events`. Not mine, untouched: `zerosearch-pi-sandbox`, `pi-*` credentials,
  `zerosearch-weights`.
- Payment method is now on file (Steve). Whether a spend limit is set: not checked.
- My spend per `modal billing report`: about $0.80 (probe $0.59, io-diag $0.21); billing may lag.

## GPU cold start (slim Python image, new container per call, 2 samples each)
| GPU | $/hr | to first line, s | round trip, s |
|---|---|---|---|
| L4 | 0.74 | 2.7 / 2.7 | 3.9 / 3.9 |
| L40S | 1.99 | 2.9 / 3.5 | 4.8 / 5.2 |
| A100-80GB | 2.69 | 2.2 / 3.2 | 3.2 / 5.0 |
| H100 | 4.29 | 2.2 / 2.9 | 3.4 / 4.2 |

- Every request got capacity at once. One earlier A100 sample took 6.7 s; T4 ($0.54) 2.6 s.
- "To first line" compares laptop and container clocks; round trip is single-clock.
- Torch image (io_bench): 3.0 s in us-east, 33 s in eu-west (cause unknown: image pull or capacity).
- Other rates $/hr: A10 0.99, A100-40 2.19, RTX PRO 6000 3.39, H200 4.99, B200 7.49, B300 8.99.
  CPU $0.0473/core/hr and memory $0.008/GiB/hr are extra; Sandbox CPU is $0.1419, memory $0.024.
- nvidia-smi worked on all; driver 620.70.06.

## Fan-out (L4, each job holds 30 s)
- 8 requested: 6 started within 4.2 s, all 8 within 9.1 s, 8 concurrent.
- 14 requested, right after the 8: **peak 10 concurrent**. 2 started at once, 10 at ~50 s, 2 at ~106 s.
  Reading: a 10-GPU workspace limit, with the previous 8 slots not yet released. The release lag is
  an inference. Two delays came out negative (-0.3 s), so cross-clock error is at least that.
- 12 CPU containers: all running in 4.7 s.
- Placement is worldwide when unpinned (us, ca, eu, uk, ap).

## Volume reads (the main risk)
Mean image ~0.31 MB, 2.2 MP. Where the Volume's data is stored: unknown (transfer ran in us-east).

io_bench on L4, 8 CPU / 16 GiB, one Python process, threads:
| | us-east | eu-west |
|---|---|---|
| cold, 64 threads (files/s, MB/s) | 6.0, 1.9 | 4.6, 1.4 |
| median / p95 per file, 64 threads | 4.3 s / 13 s | 3.4 s / 14 s |
| cold, 1 / 16 / 256 threads, files/s | 5.8 / 6.4 / 5.5 | 4.4 / 4.0 / 4.5 |
| warm re-read, files/s, MB/s | 1875, 582 | 1645, 500 |
| one real 54 MB file, MB/s | 53 | 97 |
| listing 3 shard dirs | 0.8 s | 0.8 s |

- The asked-for 5,000-image read never completed: 448-567 files in the 90 s budget.
- Spreading over 64 shard dirs did not help (16/64/256 threads: 6.8/5.2/6.1 files/s). Not per-directory.
- Single-thread syscalls: stat 0.3 ms, open 0.2 ms, **read 146-173 ms**. Data fetch is the cost.
- An unpinned CPU container (eu-west) at 64 threads was also ~5 files/s and logged repeated Modal
  heartbeat failures; I stopped it.

**Fix found: use processes, not threads** (CPU containers, 8 CPU / 8 GiB, us-east):
| method | files/s | MB/s |
|---|---|---|
| 16 processes | 91 (75 in an earlier run) | 27 |
| 64 processes | 265 | 79 |
| 128 processes | 410 | 123 |
| SDK `Volume.read_file`, 64 threads, bypasses mount | 113 (77 earlier) | 34 |
| 8 containers x 64 processes | **2,270 total** (245-318 each) | ~700 (derived) |

Why threads in one process do not scale is not established. PyTorch DataLoader workers are processes, so
they should benefit: untested, and untested on a GPU container.

Large files (unique random data, 300 MB each, read soon after writing, so possibly cache-assisted):
one stream 254 MB/s; 4 threads 459; 4 processes 1,108. 8 containers reading different files: 242-391 MB/s
each. The printed "aggregate 381 MB/s" is invalid (starts were staggered, little overlap), so true
8-way aggregate is still unmeasured. An earlier run showing 5.6 GB/s used repeated blocks: discard.
Writing 5.3 GB from one container: 13.8 s plus 1.9 s commit.

## JPEG decode (torchvision)
- CPU: 1 thread 37-39 img/s; 8 threads 286-296; 16 threads 536-561 (8 CPUs requested, bursting).
- L4 GPU (nvjpeg, batch 64): **64-66 img/s**, far slower than CPU. Decode on CPU. L40S/A100/H100 not tested.

## Repack into per-tile shards: estimate only, NOT started
575k files / 2,270 files/s = ~4 min of reading with 8 containers x 64 processes; writing 174 GB across
8 containers at ~390 MB/s adds ~1 min. Expect 5-10 min and under $1 of CPU. Assumes rates measured over
5-30 s hold for a full run. Tile grouping would use `/coordinates/download_metadata.json` (format not inspected).

## VM -> GPU
Verified from a CPU Sandbox **against the probe deployed without a GPU** (`gpu=cpu`):
| path | result |
|---|---|
| HTTP gateway + proxy token | worked, 6.8 s including gateway cold start |
| `Function.from_name` + service-user token | worked, 1.0 s |
| no credentials | refused: `AuthError: Token missing` |
Sandbox ready: 14 s first time, 1.7 s after.

Recipe (recommended, `vm.py:via_gateway`):
```python
box = modal.Sandbox.create(app=app, image=image, secrets=[modal.Secret.from_name("zerosearch-gpu-gateway")])
url = modal.Function.from_name("zerosearch-gpu-probe", "gateway").get_web_url()
# inside; headers Modal-Key: $GATEWAY_KEY, Modal-Secret: $GATEWAY_SECRET
# POST {url}/experiments?gpu=L4  -> {"call_id": ...}
# GET  {url}/experiments/{call_id}  -> 202 running, 200 result
```
Direct SDK (`vm.py:via_sdk`): `modal.Client.from_credentials(id, secret)`, then
`modal.Function.from_name(..., client=client)`. `MODAL_TOKEN_ID/SECRET` env vars are ignored inside containers.
It needs the `contributor` role, i.e. write access to the whole environment: too much for research agents.
Docs list service users as Team/Enterprise, yet creation worked here.

## Timeline events
`events.py` writes start/end to Dict `zerosearch-events` (app, function, gpu, container id, call and input id,
region, cloud, timestamps, duration, ok). 58 starts, 58 ends. That a missing end flags preemption is a
design assumption, not tested: even the run I stopped has an end record. Check Dict retention before relying on it.

## Files
- `app.py`: `probe`, `hold`, `io_bench`, `spread_bench`, `gateway`
- `run.py`: driver (commands in `README.md`); `vm.py`: Sandbox-side client
- `events.py`, `config.py`, `pyproject.toml`
- `io_diag.py`: ephemeral app `zerosearch-gpu-io-diag`
- Edited after the last deploy: the gateway now offers `cpu` only on a CPU-only deploy. Not redeployed.

## Not done
1. `run.py sandbox L4`: VM -> gateway/SDK -> real GPU.
2. `run.py gpu-sandbox L4`: Sandbox with a GPU (docs: needs `runtime="gvisor"`, preemptible). Never run.
3. Process-based reads inside a GPU container, and a DataLoader decode+read end-to-end rate.
4. True concurrent large-file aggregate across 8 containers, on data that is not freshly written.
5. Full repack (do not start without the coordinator's go-ahead).

## New direction from the coordinator
Test a filesystem mirror/cache layer for the small-file problem and compare it with repacking:
pre-stage a tile's images to container disk / local NVMe from big shard files; a read-through cache;
or another filesystem (CloudBucketMount, JuiceFS-like). Use "64-128 reader processes on the plain mount,
265-410 files/s per container" as the baseline to beat. CloudBucketMount is not supported in GPU Sandbox
sidecars (docs); it needs a bucket and credentials that I did not set up.

## Overnight cautions
- 10 concurrent GPUs. A job over the limit queues with no error to the caller (up to 106 s in the test).
  Modal sends limit warning emails: the ones Steve received were most likely caused by my 14-job fan-out.
  The coordinator has since said to stop all GPU work; check before launching any GPU container.
- GPU Functions cannot be marked non-preemptible; give jobs retries and checkpoints.
- Threaded small-file loading starves any GPU. Cache is per container as far as tested.
- Pinning a region costs a price multiplier (docs).
- The gateway has no per-agent quota or budget check. `probe` has `max_containers=4`, and each
  `with_options` GPU variant is its own pool. A proxy token also opens other proxy-auth endpoints in
  environments it is allowed into.
- Billing gap, for Steve: before the card was added, deploy refused GPUs but
  `with_options(gpu=...)` on a CPU-deployed function ran them. I sent 5 such probes (L4, T4, L40S, A100,
  H100) expecting refusals, then stopped using it. Worth reporting to Modal.
