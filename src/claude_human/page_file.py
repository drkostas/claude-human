"""Read one file that a page can reach, through the page itself, and check that it arrived whole.

A file behind a sign-in often cannot be fetched by a program, because the cookies are in the person's own
browser. A page of that site can fetch it. This starts the fetch inside the page, waits for it, and reads the
bytes back in parts through any function that runs one script in the page and returns its string (such as
`lambda code: brave.js_in(window, code)`).

    from claude_human import brave, page_file
    got = page_file.read(lambda code: brave.js_in(window, code), "/statement.pdf", starts=b"%PDF-")
    if got["ok"]:
        path.write_bytes(got["data"])

It also works in a tab that shows a PDF, which is a page of its own. An empty address reads the file that the
tab is showing.

The page counts the bytes and takes their SHA-256, and both are compared with what was read back. With `starts`,
a file that begins with anything else is not read back. The answer is then `other_file`, with the type, the
address it came from and the first words of it, because a site that refuses often answers 200 with a web page.

Only an address of the page's own site can be read, as for every script in a page. An address on another site is
answered with `blocked`. Nothing is clicked, sent or changed, and the file is dropped from the page at the end.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time

#: the most a read takes by default (a tab holds the file in memory until it is read back)
MAX_BYTES = 64 * 1024 * 1024
#: the bytes one call returns, in one string of base64. On a busy computer each call costs seconds whatever it carries,
#: so a part is large, and most papers and statements come back in one
CHUNK = 3 * 1024 * 1024

#: what each failure means, for a caller to say in words
WHY = {
    "no_answer": "the page did not answer",
    "timeout": "the file did not arrive in time",
    "http": "the site did not answer with 200",
    "blocked": "the page could not fetch the address (another site, or the connection failed)",
    "other_file": "the address gave another kind of file",
    "too_big": "the file is larger than the most this read takes",
    "not_secure": "the page is not on https, so the file could not be checked",
    "read_back": "the bytes read back differ from the ones the page fetched",
}

_TOKEN = re.compile(r"^[0-9a-f]{8,32}$")
_MARKER = re.compile(r"__PF_[A-Z]+__")

_START = r"""(function(){var T=__PF_TOKEN__,U=__PF_URL__,MAX=__PF_MAX__,HEAD=__PF_HEAD__;
var W=window.__pageFile=window.__pageFile||{};W[T]={state:'running'};
function fail(w,more){W[T]=Object.assign({state:'failed',why:w},more||{})}
(async function(){try{
 if(!(window.crypto&&crypto.subtle)){fail('not_secure');return}
 var r;try{r=await fetch(U||location.href,{credentials:'include'})}catch(e){fail('blocked',{error:String(e&&e.message||e).slice(0,120)});return}
 var m={status:r.status,type:(r.headers.get('content-type')||'').split(';')[0].trim()||null,address:r.url||null};
 if(r.status!==200){fail('http',m);return}
 var said=Number(r.headers.get('content-length')||0);if(said>MAX){fail('too_big',Object.assign(m,{length:said}));return}
 var data=new Uint8Array(await r.arrayBuffer());m.length=data.length;
 if(data.length>MAX){fail('too_big',m);return}
 for(var i=0;i<HEAD.length;i++){if(data[i]!==HEAD[i]){m.text=new TextDecoder().decode(data.subarray(0,20000)).replace(/<(script|style)[\s\S]*?<\/\1>/gi,' ').replace(/<[^>]*>/g,' ').replace(/\s+/g,' ').trim().slice(0,400);fail('other_file',m);return}}
 var h=new Uint8Array(await crypto.subtle.digest('SHA-256',data)),hex='';for(var j=0;j<h.length;j++)hex+=('0'+h[j].toString(16)).slice(-2);
 W[T]=Object.assign({state:'ready',sha256:hex,data:data},m);
}catch(e){fail('blocked',{error:String(e&&e.message||e).slice(0,120)})}})();
return JSON.stringify({started:true});})()"""

_POLL = r"""(function(){var x=(window.__pageFile||{})[__PF_TOKEN__];if(!x)return JSON.stringify({state:'none'});
var o={};for(var k in x){if(k!=='data')o[k]=x[k]}return JSON.stringify(o);})()"""

_PART = r"""(function(){var x=(window.__pageFile||{})[__PF_TOKEN__];if(!x||!x.data)return JSON.stringify(null);
var part=x.data.subarray(__PF_OFFSET__,__PF_OFFSET__+__PF_SIZE__),s='';for(var i=0;i<part.length;i+=8192)s+=String.fromCharCode.apply(null,part.subarray(i,i+8192));
return JSON.stringify(btoa(s));})()"""

_CLEAR = r"""(function(){delete (window.__pageFile||{})[__PF_TOKEN__];return JSON.stringify({cleared:true});})()"""


def _fill(template: str, token: str, **values) -> str:
    """Put each value in place of its marker in one pass, so a value is never scanned again."""
    if not _TOKEN.match(str(token)):
        raise ValueError("a token is 8 to 32 lowercase hex characters")
    marks = {"__PF_TOKEN__": json.dumps(token), **{f"__PF_{k}__": json.dumps(v) for k, v in values.items()}}
    return _MARKER.sub(lambda m: marks[m.group(0)], template)


def start_js(token: str, address: str = "", *, max_bytes: int = MAX_BYTES, starts: bytes = b"") -> str:
    """The script that starts fetching `address` in the page, or what the tab shows when it is empty."""
    return _fill(_START, token, URL=str(address or ""), MAX=int(max_bytes), HEAD=list(starts or b""))


def poll_js(token: str) -> str:
    """The script that says how the fetch went, without the file's bytes."""
    return _fill(_POLL, token)


def part_js(token: str, offset: int, size: int = CHUNK) -> str:
    """The script that returns `size` bytes of the file from `offset`, as base64."""
    return _fill(_PART, token, OFFSET=max(0, int(offset)), SIZE=max(1, int(size)))


def clear_js(token: str) -> str:
    """The script that drops the file from the page."""
    return _fill(_CLEAR, token)


def load(raw):
    """What a script answered as JSON, or None when it answered nothing that can be read."""
    try:
        return json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def gather(js, script, length: int, sha256: bytes, *, chunk: int = CHUNK) -> bytes | None:
    """The `length` bytes a page holds, read in parts with `script(offset, size)`, or None when a part did not
    come or the whole differs from the SHA-256 the page took."""
    parts = []
    for offset in range(0, length, chunk):
        part = load(js(script(offset, chunk)))
        if not isinstance(part, str):
            return None
        parts.append(base64.b64decode(part))
    data = b"".join(parts)
    return data if len(data) == length and hashlib.sha256(data).digest() == sha256 else None


def read(js, address: str = "", *, starts: bytes = b"", max_bytes: int = MAX_BYTES, wait_s: float = 60.0,
         chunk: int = CHUNK, step_s: float = 0.5, sleep=time.sleep, clock=time.monotonic) -> dict:
    """The file at `address`, read through the page `js` runs scripts in.

    {"ok": True, "data": bytes, "sha256", "length", "type", "status", "address"}, or {"ok": False, "why": <a WHY key>,
    "said": <its words>, ...} with whatever of those is known. The file is dropped from the page whatever happens."""
    token = secrets.token_hex(8)

    def failed(why: str, got: dict | None = None) -> dict:
        keep = ("status", "type", "address", "length", "text", "error")
        return {"ok": False, "why": why, "said": WHY[why], **{k: got[k] for k in keep if got and got.get(k) is not None}}

    if not (load(js(start_js(token, address, max_bytes=max_bytes, starts=starts))) or {}).get("started"):
        return failed("no_answer")
    try:
        end = clock() + wait_s
        got = load(js(poll_js(token))) or {}
        while got.get("state") in ("running", None) and clock() < end:
            sleep(step_s)
            got = load(js(poll_js(token))) or {}
        if got.get("state") == "failed":
            return failed(got["why"] if got.get("why") in WHY else "blocked", got)
        if got.get("state") != "ready":
            return failed("timeout" if got.get("state") == "running" else "no_answer", got)
        data = gather(js, lambda at, size: part_js(token, at, size), int(got["length"]),
                      bytes.fromhex(got["sha256"]), chunk=chunk)
        if data is None:
            return failed("read_back", got)
        return {"ok": True, "data": data, **{k: got.get(k) for k in ("sha256", "length", "type", "status", "address")}}
    finally:
        js(clear_js(token))
