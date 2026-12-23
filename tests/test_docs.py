"""Every example in the docs must load, so nobody copies something broken."""

import re
from pathlib import Path

import jmespath
import pytest
import yaml

from subwire.config import Config

ROOT = Path(__file__).parent.parent
FILES = ["README.md", "docs/examples.md", "deploy/README.md"]
BLOCKS = [
    pytest.param(yaml.safe_load(text), id=f"{name}-{number}")
    for name in FILES
    for number, text in enumerate(re.findall(r"^```yaml\n(.*?)^```", (ROOT / name).read_text(), re.S | re.M), 1)
    if re.search(r"^targets:", text, re.M)
]


@pytest.mark.parametrize("block", BLOCKS)
def test_example_loads(block):
    config = Config.from_dict(block)
    for macro in config.macros.values():
        used = set(re.findall(r"\$\{(\w+)\}", str(block["macros"][macro.name]["steps"])))
        assert used <= set(macro.inputs), f"{macro.name} uses an input it does not declare"
        for step in macro.steps:
            assert step.target in config.targets
            if step.select:
                jmespath.compile(step.select)


def test_the_commented_examples_load():
    text = (ROOT / "config.example.yaml").read_text()
    Config.from_dict(yaml.safe_load(text))


def _anchors(name):
    titles = re.findall(r"^#+ (.+)$", (ROOT / name).read_text(), re.M)
    return {re.sub(r"[^\w\- ]", "", t.lower()).replace(" ", "-") for t in titles}


@pytest.mark.parametrize("name", FILES)
def test_links_inside_the_repo_work(name):
    text = (ROOT / name).read_text().replace("https://github.com/Corundex/subwire/blob/main/", "/").replace("https://github.com/Corundex/subwire/tree/main/", "/")
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if link.startswith("http"):
            continue
        path, _, anchor = link.partition("#")
        file = (ROOT / path.lstrip("/") if path.startswith("/") else (ROOT / name).parent / path) if path else ROOT / name
        assert file.exists(), link
        if anchor:
            assert anchor in _anchors(file.resolve().relative_to(ROOT)), link
