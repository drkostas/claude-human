"""Whether a browser window holds text a person typed and has not sent, asked before a program closes the window.

A page forgets what was typed into it when its window closes. So a program that closes windows to free memory looks at
each one first, and leaves a window alone when `why_keep` gives a reason.

    from claude_human import brave, unsent
    why = unsent.why_keep("1234")              # None, or "2 pages hold text that was not sent"
    if why is None:
        brave.close_window("1234")

What counts on a page (`PAGE_JS`, which returns numbers and never a word of the page):

- a text box with words in it that a person can see and change, and an editor (`contenteditable`, or a frame whose
  document has `designMode` on) with words in it;
- a one-line field with words in it that a person can see and change. A search field does not count, and neither does a
  field whose words stand in the address or the title, because the page fills both by itself;
- a file that was chosen and not sent;
- a frame of another site that can be seen. Its text cannot be read from outside, so it is unknown.

A form that the page itself filled with old values counts too, so its window stays. `defaultValue` cannot tell the two
apart: a page made with React writes every typed letter into it, and then what was typed reads as what the page came with.

What stays unseen: a field inside a closed shadow root, and a choice made in a list, a tick box or a slider.

A private window always stays, because nothing can bring it back. So does a window that could not be read, since unknown
is not empty.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

from . import brave

#: numbers only: T text boxes and editors, I one-line fields and chosen files, X frames that could not be read
PAGE_JS = r"""(function(){var t=0,i=0,x=0,known='';
try{known=decodeURIComponent(location.href.replace(/\+/g,' ')).toLowerCase()+' '+document.title.toLowerCase();}catch(q){known=location.href;}
function drawn(e){var r=e.getBoundingClientRect();return e.offsetParent!==null&&r.width>1&&r.height>1;}
function go(root){root.querySelectorAll('*').forEach(function(e){
if(e.shadowRoot)go(e.shadowRoot);
var n=e.tagName;
if(e.matches(':disabled'))return;
if(n==='TEXTAREA'){if(e.value.trim()&&!e.readOnly&&(drawn(e)||e.value!==e.defaultValue))t++;}
else if(n==='INPUT'){
if(e.type==='file'){if(e.files&&e.files.length)i++;}
else if(/^(text|email|url|tel|number|password|)$/.test(e.type)&&e.value.trim()&&drawn(e)&&!e.readOnly
&&!e.closest('[role=search],form[action*=search]')&&known.indexOf(e.value.trim().toLowerCase())<0)i++;}
else if(n==='IFRAME'){var d=null;try{d=e.contentDocument;}catch(q){}
if(d)page(d);else if(drawn(e))x++;}
else if(/^(true|plaintext-only|)$/.test(e.getAttribute('contenteditable')===null?'no':e.getAttribute('contenteditable'))){
if((e.innerText||'').trim())t++;}
});}
function page(d){if((d.designMode||'').toLowerCase()==='on'&&d.body){if((d.body.innerText||'').trim())t++;}else go(d);}
page(document);return 'T'+t+' I'+i+' X'+x;})()"""


def parse(said: str | None) -> tuple[int, int] | None:
    """Pure. (typed, frames that could not be read) of one page's answer, or None when it is no answer."""
    parts = (said or "").split()
    if [p[:1] for p in parts] != ["T", "I", "X"] or not all(p[1:].isdigit() for p in parts):
        return None
    text, line, frames = (int(p[1:]) for p in parts)
    return text + line, frames


def is_private(window: str, app: str = brave.APP, *, env: Mapping[str, str] | None = None) -> bool | None:
    """Whether the window is a private one, None when the browser did not say."""
    rc, out = brave.osa(f'tell application "{app}" to get mode of window id {window}', 10, env=env)
    return None if rc != 0 or not out.strip() else out.strip() != "normal"


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def why_keep(window: str, app: str = brave.APP, *, tabs: list[dict] | None = None,
             run: Callable[[str, str], str] | None = None, private: Callable[[str], bool | None] | None = None,
             env: Mapping[str, str] | None = None) -> str | None:
    """Why the window must stay, in words for a person, or None when closing it loses nothing.

    `tabs` is the window's tabs from `brave.tabs`, read here when it is not given. `run(tab, code)` and
    `private(window)` ask the page and the window, and a test replaces them."""
    if not str(window).isdigit():
        return "it is no window of the browser"
    hidden = (private or (lambda w: is_private(w, app, env=env)))(str(window))
    if hidden is not False:
        return "it is a private window" if hidden else "the browser did not say whether it is a private window"
    if tabs is None:
        tabs = brave.list_tabs(app, str(window), env=env)
    if not tabs:
        return "its pages could not be listed"
    ask = run or (lambda tab, code: brave._js_once(str(window), code, app, tab))
    typed = dark = frames = 0
    for t in tabs:
        if (t.get("url") or "").startswith(brave.BLANK_PAGES):
            continue
        try:
            got = parse(ask(str(t["tab"]), PAGE_JS))
        except RuntimeError:
            got = None
        if got is None:
            dark += 1
        elif got[0]:
            typed += 1
        elif got[1]:
            frames += 1
    if typed:
        return f"{_n(typed, 'page holds', 'pages hold')} text that was not sent"
    if dark:
        return f"{_n(dark, 'page', 'pages')} did not answer"
    if frames:
        return f"{_n(frames, 'page shows', 'pages show')} a part of another site that cannot be read"
    return None
