"""Languages: every string the user reads is t("key"). English is the source; a key missing
in a language falls back to English, a key missing everywhere shows itself.

FROZEN signatures (interfaces.md). Owner: comp-ui. Catalogs move to one file per language
(en, zh, ja, fr first; machine translations marked until a person reviews them); the
detection adds macOS AppleLanguages and Windows GetUserDefaultUILanguage.
"""
from __future__ import annotations

import os

LANGS = ("en", "zh", "ja", "fr")

_CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "col.pid": "PID", "col.user": "USER", "col.pri": "PRI", "col.ni": "NI",
        "col.virt": "VIRT", "col.res": "RES", "col.s": "S", "col.cpu": "CPU%",
        "col.mem": "MEM%", "col.time": "TIME+", "col.command": "Command",
        "hdr.tasks": "Tasks: {tasks}, {threads} thr; {running} running",
        "hdr.load": "Load average: {a:.2f} {b:.2f} {c:.2f}", "hdr.uptime": "Uptime: {t}",
        "hdr.mem": "Mem", "hdr.swp": "Swp",
        "key.help": "Help", "key.setup": "Setup", "key.search": "Search", "key.filter": "Filter",
        "key.tree": "Tree", "key.sort": "SortBy", "key.nice_minus": "Nice -",
        "key.nice_plus": "Nice +", "key.kill": "Kill", "key.quit": "Quit",
        "ops.other_user": "Not allowed: it is another user's process",
        "ops.needs_admin": "Not allowed: needs administrator (root) rights",
        "ops.gone": "The process has already ended", "ops.protected": "The system protects this process",
        "ops.unsupported": "This system has no such operation", "ops.failed": "It failed: {detail}",
        "sig.term": "TERM (ask to end)", "sig.kill": "KILL (end now)", "sig.hup": "HUP",
        "sig.int": "INT", "sig.stop": "STOP (suspend)", "sig.cont": "CONT (resume)",
        "win.end": "End", "win.end_tree": "End the tree",
        "pending": "…",
        "hdr.day": "1 day", "hdr.days": "{n} days",
        "key.select": "Select", "key.cancel": "Cancel", "key.toggle": "Toggle",
        "key.apply": "Apply", "key.done": "Done", "key.next": "Next",
        "foot.search": "Search: ", "foot.filter": "Filter: ", "foot.filtered": "[filter: {text}]",
        "foot.user": "[user: {user}]", "foot.tagged": "[{n} tagged]",
        "menu.sort": "Sort by", "menu.signal": "Send signal:", "menu.user": "Show processes of:",
        "menu.all_users": "All users", "menu.affinity": "Use CPUs:", "menu.cpu": "CPU {n}",
        "msg.no_match": "No process matches “{text}”",
        "msg.affinity_none": "Choose at least one CPU",
        "ops.n_refused": "({n} of {total} refused)",
        "help.title": "py-htop: keys and mouse", "help.close": "Press any key to go back",
        "help.move": "move the selection", "help.tag": "tag or untag a process (then move down)",
        "help.untag": "untag all", "help.search": "search by name or command line (F3 again: next)",
        "help.filter": "show only processes that match", "help.tree": "tree view",
        "help.fold": "tree: fold, unfold the selected branch; fold or unfold all",
        "help.sort": "choose the sort column", "help.sort_keys": "sort by CPU%, MEM%, TIME+, PID",
        "help.invert": "invert the sort order", "help.user": "show only one user's processes",
        "help.nice": "priority up (nice −) / down (nice +)",
        "help.kill": "send a signal to the tagged or selected processes",
        "help.affinity": "set the CPUs a process may run on", "help.overlay": "the debug overlay",
        "help.help": "this help", "help.quit": "quit", "help.mouse_keys": "Mouse",
        "help.mouse": "click a row to select it, a header to sort by it, wheel to scroll",
    },
    "zh": {"col.command": "命令", "col.user": "用户", "key.quit": "退出", "key.help": "帮助",
           "key.search": "搜索", "key.filter": "过滤", "key.tree": "树", "key.kill": "结束",
           "ops.other_user": "不允许：这是其他用户的进程"},
    "ja": {"col.command": "コマンド", "col.user": "ユーザー", "key.quit": "終了", "key.help": "ヘルプ",
           "ops.other_user": "許可されていません：他のユーザーのプロセスです"},
    "fr": {"col.command": "Commande", "col.user": "UTIL.", "key.quit": "Quitter",
           "key.help": "Aide", "ops.other_user": "Interdit : c'est le processus d'un autre utilisateur"},
}

_lang = "en"


def detect(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    for var in ("PY_HTOP_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        v = env.get(var, "")
        if v:
            code = v.split(".")[0].split("_")[0].lower()
            return code if code in LANGS else "en"
    return "en"


def set_lang(lang: str | None) -> str:
    global _lang
    _lang = lang if lang in LANGS else detect()
    return _lang


def lang() -> str:
    return _lang


def t(key: str, **kw: object) -> str:
    s = _CATALOG.get(_lang, {}).get(key) or _CATALOG["en"].get(key) or key
    return s.format(**kw) if kw else s
