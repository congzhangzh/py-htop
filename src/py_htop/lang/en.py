"""English: the source catalog. Every key the program uses is here."""
REVIEW = "source"

CATALOG = {
    # the process list's columns (htop's own headers)
    "col.pid": "PID", "col.user": "USER", "col.pri": "PRI", "col.ni": "NI",
    "col.virt": "VIRT", "col.res": "RES", "col.s": "S", "col.cpu": "CPU%", "col.gpu": "GPU%",
    "col.mem": "MEM%", "col.time": "TIME+", "col.command": "Command",
    # the meters (a label before ": " is drawn in the label colour)
    "hdr.tasks": "Tasks: {tasks}, {threads} thr; {running} running",
    "hdr.load": "Load average: {a:.2f} {b:.2f} {c:.2f}", "hdr.uptime": "Uptime: {t}",
    "hdr.mem": "Mem", "hdr.swp": "Swp", "hdr.day": "1 day", "hdr.days": "{n} days",
    # the F-key bar and the footer
    "key.help": "Help", "key.setup": "Setup", "key.search": "Search", "key.filter": "Filter",
    "key.tree": "Tree", "key.sort": "SortBy", "key.nice_minus": "Nice -",
    "key.nice_plus": "Nice +", "key.kill": "Kill", "key.quit": "Quit",
    "key.select": "Select", "key.cancel": "Cancel", "key.toggle": "Toggle",
    "key.apply": "Apply", "key.done": "Done", "key.next": "Next",
    "foot.search": "Search: ", "foot.filter": "Filter: ", "foot.filtered": "[filter: {text}]",
    "foot.user": "[user: {user}]", "foot.tagged": "[{n} tagged]",
    # the menus
    "menu.sort": "Sort by", "menu.signal": "Send signal:", "menu.user": "Show processes of:",
    "menu.all_users": "All users", "menu.affinity": "Use CPUs:", "menu.cpu": "CPU {n}",
    # messages
    "msg.no_match": "No process matches “{text}”",
    "msg.affinity_none": "Choose at least one CPU",
    "pending": "…",
    # why an operation did not happen (ops.Reason values)
    "ops.other_user": "Not allowed: it is another user's process",
    "ops.needs_admin": "Not allowed: needs administrator (root) rights",
    "ops.gone": "The process has already ended",
    "ops.protected": "The system protects this process",
    "ops.unsupported": "This system has no such operation", "ops.failed": "It failed: {detail}",
    "ops.n_refused": "({n} of {total} refused)",
    # signals (Unix) and what Windows has instead
    "sig.term": "TERM (ask to end)", "sig.kill": "KILL (end now)", "sig.hup": "HUP (hang up)",
    "sig.int": "INT (interrupt)", "sig.stop": "STOP (suspend)", "sig.cont": "CONT (resume)",
    "win.end": "End", "win.end_tree": "End the tree",
    # the help (F1)
    "help.title": "py-htop: keys and mouse", "help.close": "Press any key to go back",
    "help.move": "move the selection", "help.tag": "tag or untag a process (then move down)",
    "help.hscroll": "scroll the list sideways; back to the start; to the selected row's end",
    "help.untag": "untag all", "help.search": "search by name or command line (F3 again: next)",
    "help.filter": "show only processes that match", "help.tree": "tree view",
    "help.fold": "tree: fold, unfold the selected branch; fold or unfold all",
    "help.sort": "choose the sort column", "help.sort_keys": "sort by CPU%, MEM%, TIME+, PID",
    "help.follow": "follow the selected process as the list moves (until you move)",
    "help.invert": "invert the sort order", "help.user": "show only one user's processes",
    "help.nice": "priority up (nice −) / down (nice +)",
    "help.kill": "send a signal to the tagged or selected processes",
    "help.affinity": "set the CPUs a process may run on", "help.overlay": "the debug overlay",
    "help.help": "this help", "help.quit": "quit", "help.mouse_keys": "Mouse",
    "help.mouse": "click a row to select it, a header to sort by it, wheel to scroll",
    "hdr.net": "Network: rx: {rx}  tx: {tx}",
    "hdr.paused": "PAUSED",
    "hdr.gpu": "GPU{n}", "hdr.vram": "VRAM", "hdr.na": "N/A",
    "help.pause": "pause or resume: freeze the list and the meters",
    "help.shots": "save the screen (w) or the whole process table (W) to files",
    "help.save": "save this view as my default (settings file)",
    "msg.saved": "Saved: {path}",
    "msg.save_failed": "Could not save: {detail}",
    "msg.settings_saved": "Saved the view as default: {path}",
    "msg.settings_bad": "Settings not used: {keys}",
}
