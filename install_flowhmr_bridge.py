"""Open the panel and reuse our launcher on the current Maya shelf.

Nothing else is changed. Remove the button from the shelf to uninstall.
"""
import ast
import os
import sys

import maya.cmds as cmds
import maya.mel as mel


def _folder():
    return os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")


def _command(folder):
    return (
        "import sys\n"
        f"_flowhmr_bridge = {folder!r}\n"
        "if _flowhmr_bridge not in sys.path:\n"
        "    sys.path.insert(0, _flowhmr_bridge)\n"
        "import flowhmr_bridge.ui\n"
        "flowhmr_bridge.ui.show()\n"
    )


def _same_install(existing, folder):
    # Match only this launcher's code, including legacy raw-string Windows paths.
    # Never execute commands found on the shelf.
    prefix, suffix = _command("").split("''", 1)
    code = existing.replace("\r\n", "\n").strip()
    suffix = suffix.rstrip()
    if not code.startswith(prefix) or not code.endswith(suffix):
        return False
    value = code[len(prefix):-len(suffix)]
    if "\n" in value or len(value) > 32768:
        return False
    try:
        path = ast.literal_eval(value)
    except (ValueError, SyntaxError, RecursionError):
        return False
    def canonical(name):
        return os.path.normcase(os.path.normpath(name))
    return isinstance(path, str) and canonical(path) == canonical(folder)


def _ensure_button(parent, folder):
    command = _command(folder)
    for item in cmds.shelfLayout(parent, query=True, childArray=True) or []:
        button = item if "|" in item else f"{parent}|{item}"
        if not cmds.shelfButton(button, exists=True):
            continue
        if cmds.shelfButton(button, query=True, sourceType=True) != "python":
            continue
        existing = cmds.shelfButton(button, query=True, command=True) or ""
        if _same_install(existing, folder):
            return button
    return cmds.shelfButton(parent=parent, label="FlowHMR", annotation="FlowHMR Bridge",
                           image1="pythonFamily.png", imageOverlayLabel="FHMR",
                           sourceType="python", command=command)


def onMayaDroppedPythonFile(*_):
    folder = _folder()
    shelf_top = mel.eval("$_flowhmr_shelf = $gShelfTopLevel")
    shelf = cmds.tabLayout(shelf_top, q=True, selectTab=True)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import flowhmr_bridge.ui

    flowhmr_bridge.ui.show()
    _ensure_button(f"{shelf_top}|{shelf}", folder)
    print(f"// FlowHMR Bridge: shelf button ready on '{shelf}'.")
