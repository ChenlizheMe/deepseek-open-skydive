"""Check README links and decode both sets of GIFs without a desktop or API key."""

import re
from pathlib import Path

from PIL import Image, ImageSequence

ROOT = Path(__file__).resolve().parents[1]


def inspect(path):
    with Image.open(path) as image:
        if image.format != "GIF" or image.info.get("loop") != 0 or not image.is_animated:
            raise ValueError(f"Expected a looping GIF at {path}")
        duration = 0
        for frame in ImageSequence.Iterator(image):
            frame.load()
            duration += frame.info["duration"]
        if duration < 1000 or image.n_frames < 25:
            raise ValueError(f"Truncated animation at {path}")
        print(path.name, image.size, image.n_frames, duration)
        return image.size, duration


def main():
    with Image.open(ROOT / "docs/logo.png") as logo:
        if logo.format != "PNG" or logo.n_frames < 2 or logo.info.get("loop") != 0:
            raise ValueError("Expected a looping title logo")
        for frame in ImageSequence.Iterator(logo):
            frame.load()
    documents = {"en": "README.md", "zh-CN": "README.zh-CN.md"}
    for lang, doc in documents.items():
        readme = (ROOT / doc).read_text(encoding="utf-8")
        if 'src="docs/logo.png"' not in readme.splitlines()[0]:
            raise ValueError(f"Missing title logo in {doc}")
        links = re.findall(r"\]\(([^)]+)\)", readme)
        for link in links:
            file = link.partition("#")[0]
            if file and ":" not in file and not (ROOT / file).is_file():
                raise ValueError(f"Broken link in {doc}: {link}")
        other = next(name for name in documents.values() if name != doc)
        if other not in links:
            raise ValueError(f"Missing language switch in {doc}")
        gifs = {link for link in links if link.endswith(".gif")}
        expected = {f"docs/{name}.{lang}.gif" for name in ("island", "dual", "pointer", "drawing")}
        if gifs != expected:
            raise ValueError(f"Incorrect previews in {doc}: {gifs ^ expected}")
    for path in sorted((ROOT / "docs").glob("*.en.gif")):
        other = path.with_name(path.name.replace(".en.gif", ".zh-CN.gif"))
        if inspect(path) != inspect(other) or path.read_bytes() == other.read_bytes():
            raise ValueError(f"Check the localized pair for {path.name}")


if __name__ == "__main__":
    main()
