"""The guard on the LinkedIn reader's computer tool: a PreToolUse hook that lets through only the
actions that open and read a conversation, never one that types, presses a key or drags, and a
click only on an item of the list of conversations.

LinkedIn's conversation list has no links, so the reader opens a conversation by clicking it, and
the computer tool that clicks also types. The reader reads strangers' messages with nobody
watching; this hook, not only the skill's words, keeps a message from making it type, or click
Send, Archive, Delete or a menu: a click must name an element by its ref, and the latest page
read (read_page or find) of the same tab that showed that ref, since the tab's last navigate or
click, must be a read_page that shows it as an item of the list of conversations. A button, a
link, a message box or a menu item is never one, and neither is an item of another list: the
extension gives every `<li>` the role `listitem`, and a click by ref lands on the middle of the
item, on whatever is drawn there. The hook reads the run's transcript for that, a file Claude
Code writes before it calls the hook (`transcript_path`), and only the results of those two
tools in it: not the model's own words.

Which list an item is in comes from the indentation of read_page's lines, one space a level: a
find result shows no structure, so it never lets a click through. The list of conversations
has no links, and a conversation's item holds its name, its time and a preview beside its menu
button. So an item is refused when anything above it is navigation, a banner, a menu, a
toolbar, a dialog, a form or another list item; when it is in no list the read shows; when it
or any item of its list holds a link (the site's navigation, and the messages of the open
conversation, each group of which names its sender by a link to their profile); when it holds a
box to write in; when it is buttons and nothing else, or holds more than one (a suggested reply,
the "Interested" and "Not interested" under a recruiter's message); and when the read was cut
short, or read with a depth or a filter that leaves out what is inside the list, which may have
left out the link that tells a list apart.

Claude Code runs it before each call of the tool, with the call as JSON on stdin; exit code 2
refuses the call and tells the model why on stderr. Anything it cannot read is refused too.

    python -I -m job_hunt.click_guard
"""

import json
import re
import sys
from pathlib import Path
from typing import Any, TextIO

COMPUTER = "mcp__claude-in-chrome__computer"
# What opening and reading a conversation needs: a plain click on its list item, scrolling the
# list or the messages, and looking. Not type, key, right_click, double_click, triple_click,
# left_click_drag or hover, nor any action the tool gains later.
READ_ACTIONS = ("left_click", "scroll", "scroll_to", "screenshot", "zoom", "wait")
# The tools whose results say what a ref is.
PAGE_READERS = ("mcp__claude-in-chrome__read_page", "mcp__claude-in-chrome__find")
NAVIGATE = "mcp__claude-in-chrome__navigate"
BROWSER_CHOICE = ("mcp__claude-in-chrome__select_browser", "mcp__claude-in-chrome__switch_browser")
REF = re.compile(r"\bref_\d+\b")
QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
# What no item of the list of conversations is inside, and what none of them holds.
AROUND_NO_CONVERSATION = ("navigation", "banner", "menu", "menubar", "toolbar", "dialog", "alertdialog", "form",
                          "listitem")
WRITES = ("textbox", "searchbox", "combobox")
# The line read_page ends with when it was cut at its length or at its number of elements.
TRUNCATED = re.compile(r"^\[(?:output )?truncated at ")
# How deep read_page reads when not told: a line at that level may hold elements it left out,
# and no line says so.
DEPTH = 15


def _strings(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(item["text"] for item in content
                         if isinstance(item, dict) and isinstance(item.get("text"), str))
    return ""


def _depth(given: dict) -> int:
    """How deep a read_page call read: from the level its lines show, the elements inside them may
    be left out. 0 when it was asked for any filter but all (which leaves out hidden elements,
    those off the screen, or all but controls) or a depth that is not a number."""
    depth = given.get("depth", DEPTH)
    if given.get("filter", "all") != "all" or isinstance(depth, bool) or not isinstance(depth, (int, float)):
        return 0
    return int(depth)


def page_reads(transcript: Path, tab: int, pending: object = None) -> list[tuple[str, str, int]]:
    """The tool, the text and the depth (see `_depth`) of each read_page and find result of `tab`
    in the transcript, in order, since the last navigate or click in that tab and the last choice of
    a browser: a ref read before any of them may name another element now.
    `pending` is the id of the click being judged, should the transcript hold it already."""
    calls: dict[str, tuple[str, Any, int]] = {}
    reads: list[tuple[str, str, int]] = []
    for line in transcript.read_text().splitlines():
        entry = json.loads(line) if line.strip() else {}
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            if entry.get("type") == "assistant" and item.get("type") == "tool_use":
                name, given = str(item.get("name")), item.get("input")
                given = given if isinstance(given, dict) else {}
                calls[str(item.get("id"))] = (name, given.get("tabId"), _depth(given))
                changes = name == NAVIGATE or (name == COMPUTER and given.get("action") == "left_click")
                # A navigate that names no tab goes to one the guard cannot tell: it may be this one.
                in_tab = given.get("tabId") == tab or not isinstance(given.get("tabId"), int)
                if (changes and in_tab and item.get("id") != pending) or name in BROWSER_CHOICE:
                    # Another browser has tabs and refs of its own.
                    reads.clear()
                    # A read asked before it ran before it, though its result may be written after.
                    calls = {key: call for key, call in calls.items() if call[0] not in PAGE_READERS}
            elif entry.get("type") == "user" and item.get("type") == "tool_result":
                name, read_tab, depth = calls.get(str(item.get("tool_use_id")), ("", None, 0))
                if name in PAGE_READERS and read_tab == tab:
                    reads.append((name, _strings(item.get("content")), depth))
    return reads


def role(line: str) -> str | None:
    """The role a read gives an element on its line: its first word once its quoted name and text
    and its refs are taken out. Text a stranger wrote is quoted, so it is never the role."""
    words = re.findall(r"[A-Za-z]+", REF.sub(" ", QUOTED.sub(" ", line)))
    return words[0] if words else None


def _lines(structure: str) -> list[tuple[int, str | None, bool, str]] | None:
    """Each line of a read once its quoted text is `""`, blank ones left out: its indentation, its
    role in lower case, whether it has a name (a quoted text right after the role) and the line.
    None when a line is indented by anything but spaces, which read_page never does."""
    lines = []
    for line in structure.splitlines():
        stripped = line.lstrip()
        if not stripped:
            continue
        if line[:len(line) - len(stripped)].strip(" "):
            return None
        named = re.match(r'[A-Za-z-]+ ""', stripped) is not None
        found = role(line)
        lines.append((len(line) - len(stripped), found.lower() if found else None, named, line))
    return lines


def _subtree(lines: list[tuple[int, str | None, bool, str]], at: int) -> list[int]:
    """The lines inside the line `at`: those after it indented further, up to the first that is not."""
    inside = []
    for number in range(at + 1, len(lines)):
        if lines[number][0] <= lines[at][0]:
            break
        inside.append(number)
    return inside


def _list_of(lines: list[tuple[int, str | None, bool, str]], at: int) -> int | None:
    """The line of the list that the item on line `at` is in, or None when anything above it is one
    no conversation is inside, or the read shows no list above it."""
    found, indent = None, lines[at][0]
    for number in range(at - 1, -1, -1):
        if lines[number][0] < indent:
            indent = lines[number][0]
            if lines[number][1] in AROUND_NO_CONVERSATION:
                return None
            if lines[number][1] == "list" and found is None:
                found = number
    return found


def _is_a_button(lines: list[tuple[int, str | None, bool, str]], at: int, names: list[str | None]) -> bool:
    """Whether the item on line `at` is buttons and nothing else: it holds more than one (the
    answers under a recruiter's message), a button in it has the item's own name, or everything
    named in it, besides the item's own name, is inside a button."""
    inside = _subtree(lines, at)
    buttons = [number for number in inside if lines[number][1] == "button"]
    if not buttons:
        return False
    if len(buttons) > 1 or names[at] is not None and any(names[number] == names[at] for number in buttons):
        return True
    in_buttons = {number for button in buttons for number in [button, *_subtree(lines, button)]}
    return all(number in in_buttons for number in inside if lines[number][2])


def _names(read: str, structure: str) -> list[str | None]:
    """The quoted name of each line of `structure`, from the `read` it was made of."""
    texts = iter(QUOTED.findall(read))
    names: list[str | None] = []
    for line in structure.splitlines():
        if not line.strip():
            continue
        quoted = [next(texts) for _ in range(line.count('""'))]
        names.append(quoted[0] if quoted and re.match(r'[A-Za-z-]+ ""', line.lstrip(" ")) else None)
    return names


def is_conversation(ref: str, reads: list[tuple[str, str, int]]) -> bool:
    """Whether the latest read that showed `ref` was a read_page that showed it as an item of the
    list of conversations (see the module's words for how that is told). Each line whose one ref,
    outside its quoted text, is `ref` must be such an item. A ref inside quoted text, or a second
    ref on a line, is text that names another element, as a message could: it says nothing of what
    that ref is."""
    for tool, read, depth in reversed(reads):
        # Quoted text is taken out of the whole read first: a message of several lines is one
        # quoted string, and a line inside it is not a line of the page.
        structure = QUOTED.sub('""', read)
        if '"' in structure.replace('""', ""):
            # Quotes that do not pair up (a read cut short): where its text ends cannot be told,
            # so a ref it names may be anything now, whatever an older read said.
            if ref in REF.findall(read):
                return False
            continue
        lines = _lines(structure)
        if lines is None:
            # Laid out as read_page never lays a read out: its levels cannot be told.
            if ref in REF.findall(read):
                return False
            continue
        at = [number for number, line in enumerate(lines) if REF.findall(line[3]) == [ref]]
        if not at:
            continue
        # A read cut short may have left out what tells the list apart (a message's link to its
        # sender), and a find shows no list.
        if tool != PAGE_READERS[0] or any(TRUNCATED.match(line[3].lstrip()) for line in lines):
            return False
        names = _names(read, structure)
        return all(_is_conversation(lines, number, names, depth) for number in at)
    return False


def _is_conversation(lines: list[tuple[int, str | None, bool, str]], at: int, names: list[str | None],
                     depth: int) -> bool:
    if lines[at][1] != "listitem":
        return False
    inside = _subtree(lines, at)
    the_list = _list_of(lines, at)
    if the_list is None or any(lines[number][1] in WRITES for number in inside) or _is_a_button(lines, at, names):
        return False
    # A line of the list as deep as the read went may hold what tells it apart, left out unsaid:
    # read at depth 1, a suggested reply's item shows no button.
    if any(lines[number][0] >= depth for number in [the_list, *_subtree(lines, the_list)]):
        return False
    items = [number for number in _subtree(lines, the_list)
             if lines[number][1] == "listitem" and _list_of(lines, number) == the_list]
    return not any(lines[number][1] == "link" for item in items for number in [item, *_subtree(lines, item)])


def refusal(event: Any) -> str | None:
    """Why the call must not run, or None when it may."""
    if not isinstance(event, dict) or event.get("tool_name") != COMPUTER:
        return f"the LinkedIn reader's guard allows only {COMPUTER} calls it can read"
    call = event.get("tool_input")
    action = call.get("action") if isinstance(call, dict) else None
    if action not in READ_ACTIONS:
        return (f"the LinkedIn reader may not use the computer tool's {action!r}: only "
                f"{', '.join(READ_ACTIONS)}. It never types, presses a key or sends anything.")
    if call.get("modifiers"):
        return "the LinkedIn reader clicks without modifier keys"
    if call.get("text"):
        return "the LinkedIn reader types nothing"
    if action != "left_click":
        return None
    ref = call.get("ref")
    if not isinstance(ref, str) or not REF.fullmatch(ref) or call.get("coordinate") is not None:
        return "the LinkedIn reader clicks only by ref, never at a place on the screen"
    transcript, tab = event.get("transcript_path"), call.get("tabId")
    if not isinstance(transcript, str) or not isinstance(tab, int) or \
            not is_conversation(ref, page_reads(Path(transcript), tab, event.get("tool_use_id"))):
        return (f"the LinkedIn reader clicks only a conversation's list item: no read_page of tab {tab} since its "
                f"last navigate or click showed {ref} as an item of the list of conversations (a find shows no "
                f"list, and an item of a list with links, a button or a box is not a conversation). Read the "
                f"list of conversations with read_page again, without depth or filter, and click the ref of the "
                f"line that says listitem.")
    return None


def main(stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr) -> int:
    # Any failure refuses: exit code 1 would let the call run.
    try:
        why = refusal(json.loads(stdin.read()))
    except Exception as error:
        why = f"the LinkedIn reader's guard could not read the call ({type(error).__name__})"
    if why is None:
        return 0
    print(why, file=stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
