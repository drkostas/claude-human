"""Whether a page asks the person to choose a new password, as JavaScript to run in the page.

Some sites accept a correct password and then send the browser to a page that asks for a new one: the old
password has expired, an administrator reset it, or the account must change it on first use. Nothing signs in
until a person picks the new password, and an automation that only knows a login form, a code box and a robot
check reads that page as an unknown step. This names it, so the person can be told what the page asks of them.

`asks_js` answers true when any of these holds on the page.

- Its address says so (`/changePassword`, `/password/expired`, `/reset-password`, `new_password` and the like),
  matched by `PATH` against the path and the query.
- A visible input carries `autocomplete="new-password"`, which is how a page marks a field for a new password.
- Two or more visible password inputs are on it and its words say so (`WORDS`, "choose a new password",
  "your password has expired").

Use it on the page a sign-in led to, where a sign-up form would not be. A sign-up form marks its password field
the same way, and the check cannot tell the two apart.

    from claude_human import password_page
    run_js(password_page.asks_js())                         # "true" or "false"
    password_page.says_change("Your password has expired")  # True
"""
from __future__ import annotations

import json
import re

#: what an address says when its page asks for a new password, matched against the path and the query with case
#: set aside. The pattern uses no lookbehind, so the same string works as a JavaScript RegExp with the "i" flag.
PATH = (r"change[-_.]?password|password[-_./]?(?:change|expired|reset|update|renew)|new[-_.]?password"
        r"|expired[-_.]?password|reset[-_.]?password|change[-_.]?pwd|pwd[-_.]?change")
#: what such a page says to a person, matched against its text with case and spacing set aside
WORDS = (r"\b(?:choose|create|set|enter|pick|type) (?:a |your )?new password\b"
         r"|\bchange your password\b"
         r"|\bupdate your password\b"
         r"|\bmust (?:change|update|reset) (?:your |the )?password\b"
         r"|\b(?:your )?password (?:has )?expired\b"
         r"|\bconfirm (?:the |your )?new password\b")


def says_change(text: str | None) -> bool:
    """True when `text` says what a page that asks for a new password says ("Choose a new password", "Your password
    has expired", "You must change your password"), whatever its case or spacing."""
    words = re.sub(r"\s+", " ", text or "").strip()
    return bool(words) and re.search(WORDS, words, re.IGNORECASE) is not None


def address_asks(url: str | None) -> bool:
    """True when an address's path or query names a password change, for a caller that has the address only."""
    return bool(url) and re.search(PATH, url.split("#", 1)[0].split("//", 1)[-1].partition("/")[2],
                                   re.IGNORECASE) is not None


def asks_js() -> str:
    """A JavaScript expression, true when the page asks the person to choose a new password (see the module)."""
    return ("(function(){"
            f"var path=new RegExp({json.dumps(PATH)},'i'),words=new RegExp({json.dumps(WORDS)},'i');"
            "var loc=(location.pathname||'')+(location.search||'');if(path.test(loc))return true;"
            "function shown(e){if(!e)return false;var r=e.getBoundingClientRect?e.getBoundingClientRect():null;"
            "var s=window.getComputedStyle?getComputedStyle(e):null;"
            "if(s&&(s.display==='none'||s.visibility==='hidden'))return false;"
            "return !r||(r.width>0&&r.height>0);}"
            "var fresh=document.querySelectorAll('input[autocomplete=\"new-password\"]');"
            "for(var i=0;i<fresh.length;i++){if(shown(fresh[i]))return true;}"
            "var pw=document.querySelectorAll('input[type=\"password\"]'),n=0;"
            "for(var j=0;j<pw.length;j++){if(shown(pw[j]))n++;}"
            "if(n<2)return false;"
            "var text=((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,4000);"
            "return words.test(text);})()")
