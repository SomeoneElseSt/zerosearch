"""Generate the deck's illustrations with OpenAI's image API. Needs OPENAI_API_KEY in the environment."""
import base64, json, os, sys, urllib.error, urllib.request
from pathlib import Path

OUT = Path(__file__).parent / "img"
STYLE = ("Absurd, deadpan corporate stock photo in the style of SoftBank investor slides; "
         "bright clean studio lighting, plain white background, sharp, photographic, no text.")
PROMPTS = {
    "problem": "A golden retriever wearing a tiny dash-cam strapped to its head, earnestly driving a miniature red car through a cardboard model of San Francisco with the Golden Gate Bridge.",
    "models": "Three animal painters in berets at easels side by side - a giraffe, a penguin and a parrot - each painting the same single red apple on a stool, in wildly different styles: one cubist, one pointillist, one pop art.",
    "monkeys": "Dozens of monkeys in tiny office chairs typing furiously on vintage typewriters in a vast server room, paper flying everywhere.",
    "hole": "Ten identical yellow ducklings in tiny hard hats all digging the same single hole, while one duckling stands aside gazing at the horizon.",
    "twitter": "A young computer science researcher in a grey hoodie and glasses sits at a clean white desk with an open laptop showing a training loss curve, calmly reading a printed research paper, while a small flock of bluebirds flies in carrying tiny rolled-up research papers in their beaks and neatly drops them onto the desk.",
    "loop": "A man in a white shirt jogging behind a bicycle has just let go of the seat, arms raised proudly, while the bicycle rides away on its own, pedalled confidently by a team of yellow ducklings wearing tiny white lab coats.",
    "hills": "Split scene: on the left, many monkeys cheerfully climbing a bright clear staircase to a gold trophy; on the right, a lone explorer with a map and a lantern walking into thick fog.",
}


def generate(name: str, prompt: str) -> None:
    body = json.dumps({"model": "gpt-image-2", "prompt": f"{prompt} {STYLE}", "size": "1024x1024", "n": 1}).encode()
    request = urllib.request.Request("https://api.openai.com/v1/images/generations", data=body, headers={
        "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as response:
        data = json.load(response)["data"][0]
    (OUT / f"{name}.png").write_bytes(base64.b64decode(data["b64_json"]))
    print(f"saved {name}.png", flush=True)


if __name__ == "__main__":
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY not set")
    names = sys.argv[1:] or list(PROMPTS)
    for name in names:
        try:
            generate(name, PROMPTS[name])
        except urllib.error.HTTPError as error:
            print(f"failed {name}: {error.code} {error.read().decode(errors='replace')[:400]}", flush=True)
        except Exception as error:
            print(f"failed {name}: {error}", flush=True)
