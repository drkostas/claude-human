"""Whether a text asks a person to do something by hand.

An assistant that needs a person should ask for a decision or a permission, then act itself. A
question or a note that tells the person to open a page, sign in, type a password or tap a button
hands the work back to them, and on a phone it may be work they cannot do at all. ``by_hand`` finds
such a sentence so a tool can refuse the text before it is sent, and say how to ask instead.

    from claude_human.tasks import by_hand, hand_ask
    by_hand("Open the settings page and tap Allow.")     # "Open the settings page and tap Allow."
    by_hand("Which account should I use?")               # None
    hand_ask('Please press "Decline" now.')              # HandAsk(sentence='Please press "Decline" now.', verb='press')

A sentence counts when it starts with one of the verbs (after "please", "then", "now", "first", a
list number or a bullet, and after a place set off by a comma, as in "In the app on your phone, open
the page"), or when the verb follows "you need to", "you should", "you must", "you
have to", "can you", "could you" or "please". Text in quotation marks is a quote, never an ask, so a
message that reports a refusal word for word passes. A sentence where someone else acts ("Should I
open a pull request?") passes too, and so does "open" used as an adjective ("Open items, each with its
date").

A name with a hyphen is a name, so "run-club has two members" passes for "run". Three things keep a compound an
act: it starts with a touch ("Tap-hold the icon", "Drag-drop the file"), its second part is an act or joins one
("Open-tap Settings"), or it acts on something ("Unplug-replug the cable"). A sentence that says a choice can
be undone passes as well ("You can open it again at any time"), because a person who chooses has to know that. Its
mark is the word "again", since only something that was there before can be opened again. A first act that is put
off ("You can install it later") is an ask, and so is a second act in the same sentence.

Two more kinds of sentence pass. A sentence that starts with the verb and goes on with a finite verb
describes a control instead of instructing the reader ("Long press turns everything off", "Tap does
nothing here"). And a sentence that starts with the verb and ends in a question mark is a question the
writer asks about its own act ("Open a pull request for the fix?"), unless the verb is a touch on a device (tap, press,
click, swipe, hold), which only the reader can do, so "Tap Allow?" is still refused. Asking the reader outright still
counts, in a question as in a statement ("Can you open the page?").

``hand_ask`` also gives the verb that made the sentence an instruction. A refusal that names it tells
the writer what to change. "Please press Decline" is refused for "press", while "Decline is the right
answer" passes, so a refusal that only quoted the sentence left the writer to guess whether the
button's name or the verb was the problem.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: what a person is asked to do by hand, as the words of an instruction
HAND_VERBS = ("open", "sign in", "sign into", "log in", "log into", "install", "plug", "unplug", "go to",
              "click", "press", "tap", "type", "enter your", "paste", "restart", "reboot", "unlock", "run",
              # gestures on a touch screen
              "pinch", "spread your fingers", "swipe", "scroll", "drag", "long-press", "long press", "double-tap", "double tap")
#: a place set off by a comma before an instruction ("In the app on your phone, open ...")
_PLACE = r"(?:(?:in|on|at|from|inside|within)\s+[^,.!?\n]{1,80},\s*)?"
#: words that may come before the verb at the start of an instruction
_LEAD = r"(?:(?:please|then|now|first|next|and|also|just)\s+|(?:\d+[.)]|[-*•])\s+)*"
#: words that turn the verb that follows into an ask of the reader
_ASKING = r"(?:you\s+(?:need|have)\s+to|you\s+(?:should|must|can)|can\s+you|could\s+you|would\s+you|please)\s+"
#: nouns that make "open" an adjective, so "Open items, each with its date" names a list and asks nothing
_OPEN_ADJECTIVE = r"open\s+(?:items?|questions?|tasks?|issues?|problems?|points?|tickets?|bugs?|threads?|work|prs?|pull\s+requests?)\b"
#: words that make the verb before them a noun in a description of a control ("Long press turns ...", "Tap is ...")
_FINITE = re.compile(
    r"\s*(?:is|are|was|were|does|did|has|had|will|would|can|could|should|may|might|must|"
    r"turns|makes|opens|closes|starts|stops|sends|shows|switches|toggles|dims|brightens|plays|pauses|"
    r"means|gives|lets|takes|goes|works|triggers|sets|runs|moves|changes)\b", re.I)
#: verbs for an act only the reader can do on a device, so a question built on one still asks the reader to do it
_TOUCH = frozenset({"tap", "press", "click", "swipe", "hold", "long press", "long-press", "double-tap", "double tap",
                    "pinch", "drag", "scroll", "spread your fingers"})
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|`[^`]*`")
#: past-tense words that say what happened, which an instruction never does
_RESULT = re.compile(r"\b(?:passed|failed|returned|showed|took|gave|ended|finished|completed|worked|printed|answered|"
                     r"read|ran|was|were|had)\b", re.I)
#: "you can" before the verb, as a statement (a question starts "can you")
_YOU_CAN = re.compile(r"you\s+can\s", re.I)
#: second parts that make a compound two acts: a hand verb of one word, or a word that joins or ends an act
_SECOND_ACT = "|".join(sorted({*(v for v in (*HAND_VERBS, *_TOUCH) if v.isalpha()), "and", "then", "through", "drop",
                               "release"}))
#: a hyphen after a verb that is no touch makes it part of a name ("run-club"), unless the second part is an act or the
#: compound has an object ("unplug-replug the cable"). A touch never starts a name here, so "tap-hold" stays an act
_NOT_A_NAME = (rf"(?!-(?!(?:{_SECOND_ACT})\b)\w+(?:-\w+)*(?![\w-])"
               r"(?!\s+(?:the|an?|your|this|that|these|those|it|them|its|all|both|each|every)\b))")
#: what is done again was there before, so the sentence says a choice can be undone ("you can open it again")
_AGAIN = re.compile(r"\bagain\b", re.I)
#: the words that close a sentence about what stays possible ("you can open it again at any time")
_STAYS_POSSIBLE = re.compile(r"\b(?:again|later|at\s+any\s+time|any\s+time|anytime|whenever\s+you\s+(?:like|want))[\s.!)]*$", re.I)
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True)
class HandAsk:
    """A sentence that tells the reader to act by hand, as written (quotations kept), and the verb in
    it that made it an instruction, as written with its spaces made single ("press", "Sign in")."""
    sentence: str
    verb: str


def _pattern(verbs: tuple[str, ...]) -> re.Pattern:
    words = "|".join(re.escape(v).replace(r"\ ", r"\s+") + r"\b" + ("" if v.lower() in _TOUCH else _NOT_A_NAME)
                     for v in sorted(verbs, key=len, reverse=True))
    verb = rf"(?!{_OPEN_ADJECTIVE})(?:{words})"
    return re.compile(rf"(?:(?P<start>^\s*{_PLACE}{_LEAD})|\b{_ASKING})(?P<verb>{verb})", re.I)


def _unquoted(text: str) -> tuple[str, list[int], list[int]]:
    """`text` with each quotation made one space, and for each of its characters where it starts and
    ends in `text`, so a sentence found in it can be given back as it was written."""
    parts, starts, ends, at = [], [], [], 0
    for m in _QUOTED.finditer(text):
        parts.append(text[at:m.start()])
        starts.extend(range(at, m.start()))
        ends.extend(range(at + 1, m.start() + 1))
        parts.append(" ")
        starts.append(m.start())
        ends.append(m.end())
        at = m.end()
    parts.append(text[at:])
    starts.extend(range(at, len(text)))
    ends.extend(range(at + 1, len(text) + 1))
    return "".join(parts), starts, ends


def hand_ask(text: str | None, verbs: tuple[str, ...] = HAND_VERBS) -> HandAsk | None:
    """The first sentence of `text` that tells the reader to do something by hand, with the verb that
    made it one, or None."""
    pattern = _pattern(verbs)
    listed = re.compile("|".join(rf"\b{re.escape(v)}\b" for v in verbs), re.I)
    plain, starts, ends = _unquoted(text or "")
    at = 0
    for gap in [*_SENTENCES.finditer(plain), None]:
        end = gap.start() if gap else len(plain)
        # "you can open it again at any time" says that a choice can be undone, which a good question has to say, and asks
        # nothing. A second act in the rest ("you can open the page again and tap Allow later") still is an ask
        found = next((m for m in pattern.finditer(plain[at:end])
                      if not (_YOU_CAN.match(m.group(0)) and _STAYS_POSSIBLE.search(rest := plain[at:end][m.end():])
                              and _AGAIN.search(rest)
                              and not listed.search(rest))), None)
        # a bare verb that ends in a question mark ("Open the PR?") is the asker offering its own next act, and a
        # question to the reader about it is not an instruction. "Could you press Decline?" still is one, and so
        # is a bare touch ("Press Decline?"), which only the reader can do
        if (found and plain[at:end].rstrip().endswith("?") and not re.match(_ASKING, found.group(0).lstrip(), re.I)
                and " ".join(found.group("verb").lower().split()) not in _TOUCH):
            found = None
        # a sentence that opens on a verb as a participle and then reports a result ("Run from this Mac against
        # staging, both test files passed 19 of 19") describes what the writer did and asks nothing. An imperative
        # does not go on to say what happened, so a past-tense result verb after the first comma marks a report.
        if found and not re.match(_ASKING, found.group(0).lstrip(), re.I):
            rest = plain[at:end][found.end("verb"):]
            if "," in rest and _RESULT.search(rest.split(",", 1)[1]):
                found = None
        # a listed verb that stands alone as a heading or label ("Open, each with a date:", "Open:") names a
        # status and asks nothing. An instruction takes an object ("Open the page"), or is asked of the reader.
        if found and not re.match(_ASKING, found.group(0).lstrip(), re.I):
            cut = at + found.end("verb")
            tail = (text or "")[starts[cut]:ends[end - 1]] if cut < len(starts) and end > 0 else ""
            if re.match(r"\s*[,:;]", tail) or not tail.strip():   # a quotation after the verb is its object
                found = None
        # a sentence that opens on the verb and goes on with a finite verb describes a control ("Long press turns
        # everything off") and asks nothing
        if found and found.group("start") is not None and _FINITE.match(plain[at:end], found.end()):
            found = None
        if found and end > at:
            return HandAsk(sentence=(text or "")[starts[at]:ends[end - 1]].strip(),
                           verb=" ".join(found.group("verb").split()))
        # the next sentence starts at a quotation inside the gap, so a sentence that opens with one keeps it
        at = next((k for k in range(gap.start(), gap.end()) if ends[k] - starts[k] > 1), gap.end()) if gap else end
    return None


def by_hand(text: str | None, verbs: tuple[str, ...] = HAND_VERBS) -> str | None:
    """The first sentence of `text` that tells the reader to do something by hand, as written, or None."""
    found = hand_ask(text, verbs)
    return found.sentence if found else None
