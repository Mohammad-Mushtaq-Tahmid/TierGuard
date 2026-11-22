"""Source-level rules: no dangerous constructs may creep into the code or the page."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "tierguard"


def py_files():
    return [p for p in SRC.rglob("*.py")]


class PageIsInert(unittest.TestCase):
    def test_script_never_builds_html_or_runs_text(self):
        js = (SRC / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\"", "setInterval(\"", "srcdoc"):
            self.assertNotIn(bad, js, bad)

    def test_html_has_no_inline_script_or_handlers(self):
        html = (SRC / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
            self.assertIn("src=", m.group(1))
            self.assertEqual(m.group(2).strip(), "")
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html, re.I))
        self.assertNotIn("javascript:", html.lower())


class CodeIsPlain(unittest.TestCase):
    def test_no_dynamic_code_or_shell_or_unsafe_loading(self):
        pat = re.compile(r"(?<![\w.])(eval|exec|compile)\(|\bpickle\b|\bmarshal\b|subprocess|os\.system|os\.popen|yaml\.load\(|shell=True|__import__\(\s*[^'\"\s)]")
        hits = []
        for f in py_files():
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#")[0]
                if pat.search(code):
                    hits.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:80]}")
        self.assertEqual(hits, [])

    def test_yaml_is_only_loaded_safely(self):
        for f in py_files():
            t = f.read_text(encoding="utf-8")
            self.assertNotRegex(t, r"yaml\.load\((?!.*Loader=yaml\.SafeLoader)", f.name)

    def test_the_only_dependency_is_pinned(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        lines = [l for l in req.splitlines() if l.strip() and not l.startswith("#")]
        self.assertTrue(lines and all("==" in l for l in lines), lines)

    def test_server_only_binds_to_loopback_by_default(self):
        t = (SRC / "ui" / "server.py").read_text(encoding="utf-8")
        self.assertIn('host="127.0.0.1"', t)
        self.assertIn("is_loopback", t)


if __name__ == "__main__":
    unittest.main()