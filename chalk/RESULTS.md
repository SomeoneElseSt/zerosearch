# Chalk vs Modal — benchmark results

Date: 2026-12-05/06 (PST). Chalk CLI 1.59.0, `chalkcompute` 2.15.2, team `zerosearch`, env `dev`.
Method: `chalkcompute.Sandbox` / `Volume` API; scripts in this dir (`exp*.py`). Every sandbox
terminated; verified `Sandbox.list_all()` shows 0 non-terminated; bench volume deleted.

## Side-by-side

| Metric | Modal | Chalk |
|---|---|---|
| CPU sandbox create → ready | ~seconds (sandboxes); GPU fn 2–3.5 s | **0.8–1.5 s** create, +0.3 s first exec |
| Small-file cold read (2,000 × 300 KB, fresh sandbox/container) | **~5–6 files/s (~1.8 MB/s)** regardless of threads/dirs/region | **2,071 f/s 1-thread → 3,632 f/s 16-thread (0.6–1.1 GB/s)** |
| Small-file write (2000 × 300 KB, 32 thr) | (transfer: ~1,717 f/s avg across 150 containers) | **3,108 f/s, 933 MB/s** from one sandbox |
| Big-file read (500 MB) | 53–97 MB/s | **904 MB/s** |
| Big-file write (500 MB) | — | 158–259 MB/s |
| GPU | L4 2.7 s $0.74/h; L40S 2.9–3.5 s $1.99; A100-80G 2.2–3.2 s $2.69; H100 2.2–2.9 s $4.29 | **none available**: `nvidia-l4`, `nvidia-t4`, `nvidia-l40s` all fail with "serverless GPU capacity is unavailable" (repeated over ~30 min) |
| Max sandbox lifetime | 24 h (`timeout`), snapshots for longer | API accepted 86,400 s and 604,800 s (24 h / 7 d); docs default 3,600 s |
| Concurrent sandboxes | workspace GPU limit 10; CPU effectively unbounded | **16 vCPU env quota** — 28 × 0.5 vCPU ran at once; burst of 60 failed past quota. Quota raiseable via dashboard (Settings > Quotas) |
| Persistent/shared storage | Volume v2 (files API) | Volume = 9p network FS mounted into sandbox (`cache=remote_revalidating`, 1 PB advertised); writes in one sandbox visible to others immediately |
| Local disk | — | `/` 25 GB, `/tmp` 126 GB per sandbox |
| Internet egress | yes | yes; example.com 200 in 0.12 s; **311 MB/s** from Hetzner mirror, 20 MB/s OVH (Cloudflare speed endpoint 403s on UA) |
| Runtime/isolation | gVisor for GPU sandboxes | gVisor (`4.19.0-gvisor`); compute_class=HOST |
| Pricing visibility | `modal billing rates` + credits | not exposed via CLI observed; dashboard only |

## Chalk caveats found

- **Async flush on mounted volumes:** a 500 MB file written then immediately terminating the
  sandbox was lost; with `os.sync()` + ~3 s settle it persisted and read back at 904 MB/s.
  Writers should sync/settle or commit before exit.
- **Two storage views:** sandbox-mounted volume = live mutable FS; SDK `read_file`/`listdir`
  sees only *committed versions* (mounted writes don't create a version). Fine for
  sandbox-to-sandbox sharing; SDK-side reads need commits.
- **Min memory ≈ 2 Gi per vCPU** (cpu=500m → min 1 Gi; cpu=4 → min 8 Gi).
- `Sandbox.list_all()` returns terminated history — filter on `status`.
- `nproc` showed 2 for cpu="1" (gVisor view); memory limits honored.
- GPU naming valid (`nvidia-l4` etc. parsed); failure is capacity/quota, not syntax.

## Recommendation

**Use Chalk for agent VMs + shared dataset volume; keep GPU jobs on Modal.**

- The Modal blocker — 5–6 files/s cold reads — does not exist on Chalk: cold cross-sandbox
  reads hit 2,000–3,600 f/s (≥300× faster). No shard-packing workaround needed; the 575k
  loose-file layout would likely work as-is (scale caveat: tested 600 MB, not 162 GiB —
  backend tier effects at full size unproven, but 9p reads across hosts held 0.6–1.1 GB/s).
- Sandbox start ~1 s and lifetime ≥24 h: fits long-lived Pi harness agents calling GPU jobs.
- 16 vCPU quota is the real concurrency cap (~16 agents at 1 vCPU); raising it is a
  dashboard request — ask Chalk about higher quota + GPU availability before relying on it.
- GPU: nothing provisioned in this env; Modal stays the GPU plane (its 2–3.5 s cold start
  is fine). If Chalk grants GPU capacity later, re-run `exp2_gpu.py`.
- Data still lives on the Modal Volume today; a Chalk-based data plane needs the 162 GiB
  re-uploaded (their egress-side pull ≈300 MB/s suggests ~9 min at line rate).
