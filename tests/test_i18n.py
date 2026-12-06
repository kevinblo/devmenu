import ast
import re
from pathlib import Path

import devmenu

SOURCE = Path(devmenu.__file__).read_text()
PLACEHOLDER = re.compile(r"\{(\w*)\}")


def tr_literals() -> tuple[set[str], list[int]]:
    keys, non_literal = set(), []
    for node in ast.walk(ast.parse(SOURCE)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr":
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                keys.add(arg.value)
            elif isinstance(arg, ast.BinOp):   # tr("{n}" + unit): the unit suffixes are listed below
                keys.update({"{n}d", "{n}h", "{n}m"})
            else:
                non_literal.append(node.lineno)
    return keys, non_literal


def test_tr_arguments_are_literals():
    assert tr_literals()[1] == []


def test_every_message_has_a_russian_translation():
    keys, _ = tr_literals()
    assert sorted(keys - devmenu.RU.keys()) == []


def test_no_unused_translations():
    keys, _ = tr_literals()
    assert sorted(devmenu.RU.keys() - keys) == []


def test_placeholders_match():
    bad = [k for k, v in devmenu.RU.items() if sorted(PLACEHOLDER.findall(k)) != sorted(PLACEHOLDER.findall(v))]
    assert bad == []


def test_usage_in_both_languages():
    assert set(devmenu.USAGE) == {"en", "ru"}
    assert devmenu.USAGE["en"].count("\n") == devmenu.USAGE["ru"].count("\n")


def test_detect_lang(monkeypatch):
    monkeypatch.delenv("DEVMENU_LANG", raising=False)
    monkeypatch.setenv("LANG", "ru_RU.UTF-8")
    assert devmenu.detect_lang() == "ru"
    assert devmenu.detect_lang("en") == "en"          # the config beats the locale
    monkeypatch.setenv("DEVMENU_LANG", "en")
    assert devmenu.detect_lang("ru") == "en"          # the variable beats the config
    monkeypatch.delenv("DEVMENU_LANG")
    monkeypatch.setenv("LANG", "C.UTF-8")
    assert devmenu.detect_lang() == "en"
