"""The setup docs tell what the setup turns on: a new config.ini has `[merge] queue = on` (kiro/install-board), so
approving a PR lets task-hub merge it. Every place that says so also says what follows, and links to the merge queue in
docs/operations.md. The links of these docs lead to a file and a heading that exist.
The keys kiro-ide.md lists for the decision view are the extension's own table (KEYS in src/page.ts).
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_brand import slug  # noqa: E402

DOCS = Path(__file__).resolve().parent.parent / "docs"
SETUP_DOCS = ("kiro-quickstart.md", "windows-quickstart.md", "kiro-ide.md", "windows.md")


def item(text):
    """The paragraph or list item that says the setup writes `[merge] queue = on` into a new config.ini."""
    parts = re.split(r"\n\s*\n|\n(?=- )", text)
    return [p for p in parts if "`[merge] queue = on`" in p and "新しく作る" in p]


def anchors(path):
    text = re.sub(r"(?ms)^```.*?^```", "", path.read_text(encoding="utf-8"))  # a `# comment` in code is no heading
    return [slug(re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h)) for h in re.findall(r"(?m)^#+ (.*)$", text)]


class SetupDocsTest(unittest.TestCase):
    def test_the_setup_docs_say_what_queue_on_does(self):
        for name in SETUP_DOCS:
            with self.subTest(name):
                found = item((DOCS / name).read_text(encoding="utf-8"))
                self.assertEqual(len(found), 1)
                self.assertIn("](operations.md#マージキュー)", found[0])
                for said in ("マージまで", "競合はエージェントが", "revert の PR", "キューを止め", "`queue = off`"):
                    self.assertIn(said, found[0])

    def test_the_links_of_the_setup_docs_lead_somewhere(self):
        for name in SETUP_DOCS:
            text = re.sub(r"(?ms)^```.*?^```", "", (DOCS / name).read_text(encoding="utf-8"))
            for target, anchor in re.findall(r"\]\((?!https?:)([^)#\s]*)(?:#([^)\s]*))?\)", text):
                with self.subTest(f"{name}: {target}#{anchor}"):
                    path = DOCS / (target or name)
                    self.assertTrue(path.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(path))

    def test_the_decision_views_keys_are_the_extensions_table(self):
        source = (DOCS.parent / "kiro" / "board-extension" / "src" / "page.ts").read_text(encoding="utf-8")
        table = re.search(r"(?ms)^export const KEYS: KeyRow\[\] = \[\n(.*?)^\]$", source).group(1)
        rows = []
        for keys, does in re.findall(r"(?s)\{ keys: \[(.*?)\],\s*does: '([^']*)'", table):
            each = ["Space" if k == " " else k for k in re.findall(r"\bkey: '([^']+)'", keys)]
            rows.append((list(dict.fromkeys(each)), does))
        self.assertEqual(len(rows), table.count("does:"))  # none is written in a way this does not read
        self.assertGreater(len(rows), 10)
        text = (DOCS / "kiro-ide.md").read_text(encoding="utf-8")
        listed = re.search(r"(?m)^\| キー \| すること \|\n\|---\|---\|\n((?:\|.*\n)+)", text).group(1)
        self.assertEqual([(re.findall(r"`([^`]+)`", keys), does) for keys, does in
                          re.findall(r"(?m)^\| (.*?) \| (.*) \|$", listed)], rows)


if __name__ == "__main__":
    unittest.main()
