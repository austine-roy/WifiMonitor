"""Translations: every string the staff/family screens ask for exists in Hindi, Malayalam and Tamil, with the same
placeholders – so a forgotten or broken translation fails the build instead of showing up at 3 a.m."""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from carehub.rules import ALERT_KINDS      # noqa: E402

WEB = os.path.join(ROOT, "web")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()
KEY = re.compile(r"""(?:^|[{,\s])(['"])((?:\\.|(?!\1).)*)\1\s*:\s*(['"])((?:\\.|(?!\3).)*)\3""", re.M)


def dicts():
    src = read(os.path.join(WEB, "i18n.js"))
    out = {}
    for lang in ("en", "hi", "ml", "ta"):
        body = re.search(r"const %s = \{(.*?)\n  \};" % lang, src, re.S).group(1)
        out[lang] = {m.group(2).replace("\\'", "'"): m.group(4) for m in KEY.finditer(body)}
    return out


def used_keys():
    keys = set()
    for fn in os.listdir(WEB):
        if not fn.endswith((".html", ".js")) or fn in ("i18n.js", "qr.js", "scene3d.js", "sw.js"):
            continue
        s = read(os.path.join(WEB, fn))
        for pat in (r"""\bT\((['"])((?:\\.|(?!\1).)*)\1""", r"""\bCH\.t\((['"])((?:\\.|(?!\1).)*)\1""",
                    r"""[^.\w]t\((['"])((?:\\.|(?!\1).)*)\1""", r"""data-t=(")([^"]*)\""""):
            for m in re.finditer(pat, s):
                k = m.group(2).replace("\\'", "'")
                if not k.startswith("tour.") or k in ("tour.",):
                    keys.add(k)
    # labels passed through T(l)/t(l) from arrays
    keys |= {"Live monitor", "Live 3D", "Handover", "Analytics", "Admin", "All rooms", "With alerts", "Asleep", "Awake",
             "Out of room", "Offline", "Residents", "Sensors offline", "Critical alerts", "Warnings", "Room checks due",
             "critical", "warning", "info"}
    keys |= {f"tour.{i}.{p}" for i in range(1, 6) for p in "tx"} | {"family.note"}
    # close-alert reasons, alert types, family-page words sent by the server
    common = read(os.path.join(WEB, "common.js"))
    reasons = re.search(r"const REASONS = \{(.*?)\n  \};", common, re.S).group(1)
    keys |= set(re.findall(r"'([^']+)'", reasons)) - {"_"}
    keys |= {"kind:" + k for k in ALERT_KINDS}
    keys |= {"a good night", "a fair night", "a restless night", "about as active as usual", "quieter than usual",
             "more active than usual"}
    return keys


class I18nTest(unittest.TestCase):
    def test_every_used_string_is_translated(self):
        d, keys = dicts(), used_keys()
        self.assertGreater(len(keys), 150)
        for lang in ("hi", "ml", "ta"):
            missing = sorted(k for k in keys if k not in d[lang])
            self.assertEqual(missing, [], f"{lang}: missing translations")

    def test_languages_have_the_same_entries(self):
        d = dicts()
        self.assertEqual(set(d["hi"]), set(d["ml"]))
        self.assertEqual(set(d["hi"]), set(d["ta"]))

    def test_placeholders_and_markup_survive(self):
        d = dicts()
        ph = lambda s: sorted(re.findall(r"\{\w+\}", s))
        for lang in ("hi", "ml", "ta"):
            for k, v in d[lang].items():
                src = d["en"].get(k, k)
                self.assertEqual(ph(v), ph(src), f"{lang}: placeholders differ in {k!r}")
                self.assertEqual(v.count("<b>"), src.count("<b>"), f"{lang}: bold markup differs in {k!r}")
                self.assertNotEqual(v.strip(), "", f"{lang}: empty translation for {k!r}")

    def test_server_words_match(self):
        """Family-page phrases come from carehub/family.py – they must be the keys we translate."""
        src = read(os.path.join(ROOT, "carehub", "family.py"))
        for w in ("a good night", "a fair night", "a restless night", "about as active as usual", "quieter than usual",
                  "more active than usual"):
            self.assertIn(f'"{w}"', src)


if __name__ == "__main__":
    unittest.main()
