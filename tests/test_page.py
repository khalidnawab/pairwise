import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).parent.parent / "pairwise" / "page" / "template.html"
PLACEHOLDER = "__PAIRWISE_PAYLOAD__"


def html():
    return TEMPLATE.read_text(encoding="utf-8")


def test_placeholder_exactly_once_inside_payload_script():
    assert html().count(PLACEHOLDER) == 1
    assert f'<script id="payload" type="application/json">{PLACEHOLDER}</script>' in html()


def test_no_words_that_reveal_the_source():
    text = html().lower()
    for word in ("ideal", "human", "trace", "anthropic", "model_slot", "gpt"):
        assert word not in text, word
    assert not re.search(r"\bmodel\b", text)


def test_no_visible_mention_of_claude():
    text = html().replace("window.claude", "").lower()
    assert "claude" not in text


def test_draft_and_markdown_features_present():
    text = html()
    assert "saved_at" in text and "pagehide" in text and "visibilitychange" in text
    assert "You have unsent changes. Submit to save them." in text
    assert 'h("hr")' in text and "start:" in text


def test_no_external_resources_and_title():
    text = html()
    assert not re.search(r'(src|href)\s*=\s*"https?://', text)
    assert re.search(r"<title>[A-Z][\w ]{3,40}</title>", text)


def test_db_paths_and_capability_use():
    text = html()
    assert 'db.doc("ratings/" + uid)' in text
    assert 'claude.use("db")' in text and 'claude.use("user")' in text
    assert "innerHTML" not in text


def test_eight_point_scale_and_dimensions():
    text = html()
    assert "[1, 2, 3, 4, 5, 6, 7, 8]" in text
    for dim in ("accuracy", "completeness", "safety", "usefulness"):
        assert f'"{dim}"' in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_script_parses(tmp_path):
    scripts = re.findall(r"<script>(.*?)</script>", html(), re.S)
    assert len(scripts) == 1
    js = tmp_path / "page.js"
    js.write_text(scripts[0], encoding="utf-8")
    subprocess.run(["node", "--check", str(js)], check=True)


def test_submit_does_not_touch_the_shared_draft_timer_after_awaiting():
    # After the await the rater may be on another task with its own pending draft write;
    # clearing the shared timer then would drop that draft.
    body = re.search(r"async function onSubmit\(ev\) \{(.*?)\n  \}\n", html(), re.S).group(1)
    before, after = body.split("await writeWithRetry", 1)
    assert "draftTimer" not in after
    assert "if (draftTask === t) flushDraft();" in before
