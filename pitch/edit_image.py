"""Edit a deck image with OpenAI's image edit API, using extra reference images. Needs OPENAI_API_KEY.
Usage: edit_image.py OUT_NAME PROMPT BASE.png [REF.png ...]"""
import base64, os, sys
from pathlib import Path
import requests

OUT = Path(__file__).parent / "img"

if __name__ == "__main__":
    if not os.environ.get("OPENAI_API_KEY") or len(sys.argv) < 4:
        sys.exit(__doc__)
    name, prompt, images = sys.argv[1], sys.argv[2], sys.argv[3:]
    files = [("image[]", (Path(p).name, open(p, "rb"), "image/png")) for p in images]
    response = requests.post("https://api.openai.com/v1/images/edits", timeout=300,
                             headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                             data={"model": "gpt-image-2", "prompt": prompt, "size": "1024x1024"}, files=files)
    if response.status_code != 200:
        sys.exit(f"failed: {response.status_code} {response.text[:400]}")
    (OUT / f"{name}.png").write_bytes(base64.b64decode(response.json()["data"][0]["b64_json"]))
    print(f"saved {name}.png")
