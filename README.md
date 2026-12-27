![claude-human](docs/images/banner.png)

# claude-human

claude-human is a small set of tools for a Mac that a person and an agent share. I run a system on my own Mac that hands tasks to me on my phone when it needs a person (approve a password prompt, look at a window, type a password at the lock screen). These are the parts of it that are not tied to that system.

There are eight pieces.

- `claude_human.screenshot` captures the screen or one window through ScreenCaptureKit, lists the windows a person works in, and tells a locked screen apart from a password panel.
- `claude_human.unlock` types a password at the lock screen or into a SecurityAgent password panel through Karabiner's virtual HID keyboard, and then checks that it worked.
- `claude_human.station` shows one window of the Mac on a phone and turns the person's taps and keys into clicks and key presses on the Mac, so a person can do a step on the Mac from anywhere.
- `claude_human.notify` sends a message to a person through an ntfy server, with a file as the fallback, and plugs into a scheduled watcher.
- `claude_human.outside_watch` runs on a second machine and tells a person when the first one, which sends all the messages, has stopped answering.
- `claude_human.tasks` asks a person to do a step once, tells them, and closes the task only when a check says it is done. `claude-human task serve` serves the tasks over HTTP for an app.
- `@drkostas/claude-human-client` (in `client/`) is a typed TypeScript client for that server.
- `@drkostas/expo-ntfy` (in `js/`) gets messages from a self-hosted ntfy server to an Android phone without Firebase, through a native foreground service that an Expo config plugin adds to the app.
- `@drkostas/expo-adb-keeper` (in `adb-keeper/`) turns an Android phone's wireless debugging back on after a restart, so a machine that reaches the phone over a VPN can bring adb back without a cable. See [adb-keeper/README.md](adb-keeper/README.md).

The Python parts need macOS, except `claude_human.notify` and `claude_human.outside_watch`, which run anywhere Python does. `@drkostas/expo-ntfy` needs an Expo app, and the client runs anywhere `fetch` does.

## Install

```bash
pip install 'claude-human[macos]'
claude-human build-tools
```

`build-tools` compiles the two helpers into `~/.local/share/claude-human/bin` (change it with `--out` or `CLAUDE_HUMAN_BIN_DIR`). It needs the Xcode command line tools and git. The lock screen helper also needs [Karabiner-Elements](https://karabiner-elements.pqrs.org/) installed, because it talks to Karabiner's virtual HID daemon.

```bash
claude-human build-tools --only sckshot --bundle-id org.example.sckshot --identity "Apple Development: Your Name (TEAMID)"
claude-human build-tools --only vhid --pqrs-commit <commit>
```

The signing identity defaults to the first "Apple Development" identity in your keychain, and to an ad-hoc signature when there is none. With an ad-hoc signature the Screen Recording grant does not survive a rebuild, because macOS ties it to the signature. Keep the bundle id the same between builds for the same reason. `--identity none` skips signing (CI uses it). An app that is already signed with a certificate is kept as it is when no certificate can be read, and the build exits with 3.

### A signed app for a Python program

A launch agent written in Python is judged by the binary that runs it. Homebrew's Python.app is signed ad hoc, so a grant given to it is lost at the next Python upgrade. `python-app` builds a small signed app that runs Python, and the grant is then held against its bundle id and your certificate:

```bash
exe="$(claude-human python-app "$HOME/Applications/My Agent.app" --bundle-id dev.example.agent)"
"$exe" -m my.agent
```

It rebuilds only when the bundle is not current, so it is safe to run at every install.

## Screenshots

```bash
claude-human windows                                   # the ordinary windows on the desktop that shows, as JSON
claude-human windows --all                             # every desktop's windows, each with on_screen
claude-human screenshot --out screen.png               # the main display
claude-human screenshot --out safari.jpg --app Safari --max-width 1200
claude-human state                                     # locked? password panel up? a system dialog holding focus?
```

```python
from claude_human import screenshot

wid = screenshot.resolve("Safari", None)               # look the window up again on every request
jpeg, width, height = screenshot.frame(wid, max_width=1100, quality=0.55)
```

A few things I learned while building this.

- On recent macOS the older capture call (CGWindowListCreateImage) still works but is throttled to about one frame every 30 seconds. ScreenCaptureKit is not throttled, but its async completion never fires through PyObjC, so `sckshot` is a small Swift tool that the Python side runs. The old call is kept as a fallback.
- A window id changes every time its application restarts. Store the application name and look the id up again (`resolve`), or a stored id can reach a different window.
- When one window is asked for and the fallback cannot find its rectangle (for example, it is on another desktop), `capture` returns nothing. It never returns the whole screen in its place, because that would show every other window to someone who was given one.
- `frame` returns nothing at once while the session is locked. macOS refuses the capture then, and the fallback would block for 30 seconds and return black.
- A SecurityAgent password panel sets the same "locked" bit as the lock screen, while the desktop behind it is live. `auth_prompt()` finds the panel (a small SecurityAgent window, between the size of its helper windows and the size of the lock screen), and `frame` still captures when one is up.
- Without the Screen Recording grant, macOS lists windows with empty titles. Empty titles are the sign that the grant is missing.

## Handing a window to a person

The station is a small web server. It streams one window (or the whole display) as MJPEG, and its page turns the phone into a trackpad for that window. One finger moves a pointer drawn on the page, a tap clicks, a long press is a right click, two fingers scroll or pinch to zoom, and a double tap held down drags. There are buttons for the keyboard, Esc, Return, Tab and Spotlight.

```bash
claude-human station                          # http://127.0.0.1:8789/view, token in ~/.config/claude-human/station-token
claude-human station --app "System Settings"  # the token can reach this app's window and nothing else
claude-human prepare "System Settings" "open x-apple.systempreferences:com.apple.LoginItems-Settings.extension" "wait 1"
```

The station listens on 127.0.0.1 only, and it refuses any other address. Every click it accepts is a real click on the Mac, so reach it through something that adds its own login and encryption in front of it (a private network proxy such as `tailscale serve`, or an SSH tunnel), never directly.

The token travels only in the `Authorization: Bearer` header. The page at `/view` carries no secret. An app that embeds it hands the token in through `window.__stationGrant(token)` or a `postMessage` of `{type: "station:grant", grant}`, and a page opened in a plain browser asks for it in a password field. A token in a URL is ignored, because URLs end in histories, logs and share sheets.

```python
from claude_human.station import Grant, StationAuth, Unavailable, make_server

class MyAuth(StationAuth):
    def check(self, secret):                  # who is this token, right now
        task = my_store.task_for_token(secret)
        return Grant(master=False, station=task.window, holder=task.person) if task else None

    def app_for(self, grant):                 # the app this grant may drive (None is the whole display)
        try:
            return my_store.app_of(grant.station)
        except my_store.Down as e:
            raise Unavailable(str(e))         # refused, never widened to the whole display

    def perform(self, grant, act, run):       # a Spotlight press, to record who did it
        return run()

    def on_input(self, grant, msg, result):   # every tap and key, after it was handled
        pass

make_server(MyAuth(), port=8789).serve_forever()
```

How it keeps a person to the window they were given.

- `check` is asked on every request, so a grant you revoke stops working at once.
- A pinned grant (`master=False`) streams and drives the window of the app that `app_for` names, whatever the request asks for. It cannot list windows or choose a window id.
- When that app is not on the visible desktop, the picture ends and taps are refused. Neither falls back to the whole display, because the same point on the display is whatever the person at the Mac is looking at.
- When `app_for` cannot answer, it raises `Unavailable` and the request is refused. Returning None there would turn a passing database error into access to the whole screen.
- Taps are refused while the Mac is locked and while a system dialog holds focus, and the page says why. macOS drops synthetic input in both cases while it still reports success.
- The reason for a refusal goes to the server's log, never to the caller, and the token is never logged.
- Text is typed by pasting it and pressing Command+V, because synthetic characters do not reach SwiftUI text fields. The clipboard is put back afterwards.

`prepare` runs a recipe before the person arrives (`open`, `wait`, `search`, `type`, `key`, `click`, `scroll`, `activate`), so a shared window shows the item this task is about. `--phase place` runs only `open` and `wait`, which are safe on a desktop nobody is looking at. `--phase input` runs the rest once the person is looking at the window, because macOS sends a synthetic key to the frontmost app wherever it is. Every input step whose input the Mac refused is a failed step, and the run ends with `<app>: still open` only when the window is still there.

The station needs Screen Recording (for the picture and the window titles) and Accessibility (for the clicks) for the process that runs it.

To press keys in one window yourself (to check a keyboard setting, or to answer a dialog an agent may
answer), ask the running station rather than posting events, since it already holds the Accessibility
grant.

```bash
claude-human key --window 1234 cmd+ctrl+left cmd+ctrl+right --json
```

It waits until nobody has used the keyboard, mouse or trackpad for `--idle` seconds (120 by default),
brings the window forward with yabai when another one is in front, presses each combination in turn,
stops at the first one the station refuses, and puts the window that was in front back. The token comes
from `--token-file`, `$CLAUDE_HUMAN_STATION_TOKEN` or the station's own token file. yabai reports only
the windows it manages, so when it has no answer the front window is the frontmost application's first
window in the window server's list (a system dialog, or an app yabai leaves alone).

The station refuses a click (`down`, `click`, `dblclick`) in a named window unless that window is the
topmost one at the point, and its refusal names the window on top (`on_top`). A click lands on whatever
is on top there, so a click meant for a window behind another would reach the other one. A release or
a drag after an accepted press is never refused, so a button is never left held down.

## Putting a file into a page in the browser

```bash
claude-human brave https://example.org/expenses/new form.js --keep-open   # WINDOW 1234 on stderr
claude-human brave upload 1234 'input[type=file]#receipt' /path/to/receipt.pdf \
    --done "document.querySelector('#receipt-name').value"
```

`brave upload` puts one file or several into a page's `<input type=file>` in a window the browser
already shows, as if the person had chosen them, and prints the result as JSON. Each file is sent into
the page in parts, each part checked as it lands and the whole checked by its CRC-32, so a part that is
lost or out of place stops the upload instead of giving the page a different file. In the page the
files are set on the input together and the input fires `input` and `change`, so the page's own upload
starts. `--done` names a value the page fills once its upload has finished, and the command waits until
that value is not empty and has stayed the same for `--settle` seconds (4 by default), because some
pages upload more than once for one change. It refuses before it sends anything when a file is larger
than `--max-bytes` (25 MB by default), when several files go to an input without `multiple`, or when
the selector names no file input. File contents never appear in an error or a log.

The same parts carry long scripts. `brave.js_in` and `brave.run` send a script longer than one call can
carry (4 MB) in checked parts and run it in the page with an indirect eval, which gives it the same
global scope and the same result. AppleScript passes a long script to `osascript` on its standard
input, since macOS holds a program's arguments to about 1 MB in all.

Two facts for scripts sent this way. They run in the browser's isolated world for AppleScript, which
shares the page's DOM and not its JavaScript, so the page's own functions and libraries are not visible
there (add a `<script>` element to the page to reach them). And a window that is not on screen captures
blank with `screencapture -l`, so bring it on screen before taking a picture of it.

## Running a script in a tab that is already open

```bash
claude-human brave --tab-url forms.example.org/apply step.js   # TAB <id> WINDOW <id> on stderr
```

`--tab-url` runs the script in the one open tab whose address contains the given text, on the page it
holds now. Nothing is loaded and no window or tab comes forward, so a form filled in by an earlier step
keeps its values, which loading the page again would clear. When no tab matches, or more than one does,
it refuses before anything runs (exit 2) and says how many matched. A tab in the background runs a
script as well as the active one.

The tab may be one the person opened, so password and payment fields are out of its reach, with no
option to change that. A tab on a payment provider's host, or a page that holds a payment provider's
frame or a card field, is refused before the script runs. A guard goes into the page first and stops
a script at its first write to a password input (its value, its type, a value attribute, or text typed
into it), and leaves the input as it was. Each refusal says that password and payment fields are not
filled by this tool and stay with the person or their password manager, and exits 2. The guard is on
only while the call runs, and only for scripts this tool runs, so the page's own scripts never meet it.

`--window ID` takes the browser's own window id, the WINDOW line a `--keep-open` run prints. An id the
browser does not know (a window manager's id, or a window that has closed) is refused at once with that
reason. It used to wait out the whole timeout and then name the page's condition.

`--profile FOLDER` opens the window in one of the browser's profiles, so two accounts of one site can each
stay signed in, one per profile. `claude-human brave profiles` lists them as folder and name ("Default",
"Profile 1"). A folder the browser does not have is refused, because a Chromium browser given a new folder
makes an empty profile there and the page would be signed in to nothing. Add `--new-profile` to make one
on purpose. A `--keep-open` window is reused only by a run in the same profile.

A window is written down the moment it opens, with who asked for it, the process and what it is for, because a
script that is killed closes nothing. The files are in `~/.local/state/claude-human/browser-windows`, one per window, and hold
no address and no page title.

```bash
claude-human brave windows                # one JSON object per open window, "left": true when its script has ended
claude-human brave windows --close-left   # close those, and say what came of each
```

A run closes its own window, and also when a time limit or a closed terminal ends it. `--close-left` is for the one that
was killed outright, or whose close did not work, so run it now and then from a scheduler. It leaves a window
alone that has the focus or more than one tab, because the person may work in it by now, and says so. A `--keep-open` window is never one
of them. `CLAUDE_HUMAN_OPENER` names who opens the windows of a process (by default the tmux session), and
`CLAUDE_HUMAN_DESKTOP` is the uuid of the desktop they open on, which needs yabai.

A new profile starts with "Allow JavaScript from Apple Events" (View, Developer) off. The browser then runs
no script in its windows, and a run says so at once (`brave.ScriptingOff`) instead of waiting out its
timeout. A new profile can also ask "Close all tabs?" before it closes a window of several tabs, so a run
closes its own window tab by tab (`brave.close_window`). And with more than one profile, a browser that last
quit with no window open shows its profile picker at the next start, so `brave.start` and `brave.restart`
name a profile then and count only once the browser lists a tab.

```bash
claude-human brave profiles                                            # Default<TAB>Person
claude-human brave https://example.org/ read.js --profile "Profile 1"  # in that profile's window
```

## A paper from the person's library

```bash
claude-human library-paper 10.1000/example --out /path/to/folder \
    --proxy 'https://proxy.library.example.edu/login?url='
```

A university library gives its members the papers it pays for through a proxy, and the person's own browser is
already signed in to it. `library-paper` opens the paper there in a window of its own, reads the PDF through the
page and closes the window. Nothing is clicked, and the answer is JSON.

Some publishers check that a person is there before they give the PDF. This never tries to pass such a check. It
answers `bot_check`, exits 3 and leaves the window open, so that a person can do that one step. Then the same
command with `--window ID` goes on in that window and saves the file. Without the library's sign-in it answers
`sign_in`, and when the library has no such paper `no_pdf`.

Try a free copy first, and use this for one paper that a person needs. A library's contracts forbid collecting many.

The part that reads a file through a page is `page_file.read`, and it works for any file behind a sign-in (a
statement, a ticket) on a site where a script can run in the page.

## A saved login, and a tap on a phone

```bash
claude-human brave has-login example.org      # exit 0 saved, 1 not, 2 the login stores could not be read
claude-human android tap --serial 192.0.2.10:5555 --package com.example.app 540 1200 --json
claude-human android read --serial 192.0.2.10:5555 --package com.example.app --json
```

`brave read-many` runs one script on a list of pages of a site, in one window, and waits between them.
Before the script runs it looks at how the page was answered. After "too many requests" (429), 503 or no
answer it waits a minute and asks again, longer each time. Each answer is a line in the output file as soon as
it is read, so the same command goes on from where it stopped. `page-picture` draws a local HTML file, or an
address, into a PNG the way a phone shows it, with no window and none of your sign-ins (it needs
`pip install 'claude-human[pdf]'` and `playwright install chromium`).

```bash
claude-human brave read-many urls.txt read.js answers.jsonl --pace 5
claude-human page-picture report.html report.png --width 390
claude-human page-picture report.html report.png --tallest 2   # report-1.png, report-2.png ... for a chat
```

`brave has-login` reads only the address column of a copy of each profile's login store, never a
password, so it asks for nothing and shows nothing. `android tap` taps only when the app's own window
has focus (`mCurrentFocus`, which names a notification shade, a dialog or the lock screen when one lies
over the app), and refuses on a locked phone. When the app is not in front it starts the app and does not
tap, because the point was aimed at a screen that was not this app's. The report then names the window now
in front (`focus_after`), so the caller reads the screen again and aims anew. `--open-and-tap` taps right
after starting the app instead. It starts the app by
its launcher activity (`am start -n`), then by the launcher intent limited to the package, then by a link
the app opens (`--link`, or one the package knows for the app), because some phones name a launcher
activity that `am start -n` then reports as missing; the report says which way worked (`launched`), and
`android launch` does only that step.
It also waits, up to `--wait` seconds, until no heads-up notification shows (a banner takes no focus,
so `mCurrentFocus` misses it), no call rings or runs, nobody has used the phone for `--idle` seconds,
and a band of the screen around the point hashes the same twice (an animating drawer takes a tap meant
for what comes after it). It refuses with the reason when one does not hold. After the tap it reads the
view tree back with `uiautomator dump` and reports the focused window and the texts that appeared and
went (`--json` for the whole report, `--out` for a screenshot).

`android read` reads the app's screen from the view tree: each node's text or description, its resource
id, its bounds and whether it is clickable or scrollable. It reads nothing on a locked phone or while
another window has focus, and refuses when the focus or the lock changed during the read, so a launch
that failed quietly cannot hand back another app's screen. Nodes of other packages are left out and
counted (`left_out`); `--no-start` refuses instead of starting the app, and `--xml` saves the tree.

`android is-free` says whether nobody is using the phone now, for a program that is about to open
something there or replace an app. The phone is in use while its screen is on and unlocked, while an app
shows over the lock screen, and during a call. It reads once and touches nothing. A phone that does not
answer counts as in use, so the program waits. Exit 0 means free and nothing else does (3 is in use), so
`claude-human android is-free --serial HOST:PORT && ...` also stops when the command itself fails. `--json`
gives the reason.

## A pinch on a phone, and reading the page it changed

```bash
claude-human android browser --serial 192.0.2.10:5555 --package com.android.chrome --open http://127.0.0.1:8000/page.html
claude-human android pinch --serial 192.0.2.10:5555 --package com.android.chrome 540 1200 --in --slow
claude-human android browser --serial 192.0.2.10:5555 --package com.android.chrome \
    --url http://127.0.0.1:8000/page.html --eval "visualViewport.scale"
```

`adb shell input` has one finger, so it cannot pinch. `android pinch` writes two fingers as the touch
screen's own multi-touch events (`/dev/input/event*`, which the adb shell user may usually write), so the
gesture goes through Android's touch handling into the app as real fingers do. It waits for the same
checks as `android tap`, refuses on a locked phone or a turned screen, and always lifts both fingers at
the end, also when it is stopped half way. `--span` is the fingers' distance at the wide end in pixels,
and `--slow` takes four times as long.

`android browser` opens an address in a Chromium browser on the phone (`am start`), and runs a script in
the tab that shows an address through the browser's debugging socket, forwarded over adb, then prints
its value as JSON. It needs USB debugging on, as every adb command does. A test that pinches a page reads
the result this way: the page's own state, where an element sits, the browser's zoom.

## Installing an APK over a weak link

```bash
claude-human android install --serial 192.0.2.10:5555 app-release.apk --package com.example.app
claude-human android install --serial 192.0.2.10:5555 --clear
```

`adb install` sends the whole file in one session, and over a slow mobile link or a VPN that session can
drop part way. adb then holds the device as offline, and every later try fails at once until the
connection is made again. `android install` sends the APK in pieces of 4 MiB (`--piece-kb`) into a
folder of its own on the phone (0700, `--folder`), checks each piece by its md5, and after a piece that
did not arrive disconnects the device, connects it again and reads the piece's md5 once more before the
next try (`--tries`, `--piece-s`). The md5 decides, not adb's exit code, because a push can arrive whole
while adb says "failed to read copy response: EOF". Each further try waits a little longer, and the first
piece a run sends gets more tries (`--first-extra`), since the first push after a quiet link fails most often.
On a link that is slow as well as weak, a push that has to stay up for a minute or more is the one that fails, and
it fails again in every try. So a piece that fails is sent again in parts that are half as big (down to
`--min-part-kb`), and a run that has seen a slow push starts the next pieces in parts at once, so that each push
stays under about half of `--slow-s` seconds at the speed the last one had. Each part is checked by its md5 like a
piece, the parts are made into the same piece on the phone and checked as a whole, and a part that arrived is not
sent again in the next try or the next run. A try that failed says how long it ran and whether the link answered again.
The pieces stay between runs, so a run after a failure sends only what is missing. It joins them on the
phone, checks the whole file by its md5, and runs `pm install` there in the background (`--install-s`),
so a link that drops during the install does not stop it. With `--package` it then checks the installed
copy by its md5. The folder is removed once the install succeeds, and `--clear` removes the pieces a
failed run left. An APK can carry secrets of the app it builds, which is why the folder and each piece
are readable by the shell user only.

An install on the phone can wait for a person. Google Play Protect may ask about an app it has not seen
before, and the install goes on only once someone answers on the phone. A run that ends while such a
dialog holds the install says so (`waiting_for` with `--json`), and the next run finds that install still
running, waits for it and starts no second one. With `--package`, a phone that already runs the file is a
success with nothing sent.

Replacing an app closes it, so an install can take away what a person is doing. With `--only-when-free` the
phone is asked whether somebody may be using it once the file is whole there, right before the install starts,
because a person can pick the phone up while the pieces are sent. A phone in use installs nothing, keeps the file
for the next run, and the command exits 3, as `android is-free` does (`outcome` is `waiting` with `--json`, and
`in_use` says why).

## New photos on a phone

```bash
claude-human android files --serial 192.0.2.10:5555 --since 2026-01-31T15:00:00+02:00 \
    --wait 3600 --pull ./photos --sheet ./photos/sheet.jpg
```

`android files` waits until the person has taken their photos and gives them to you. It lists the
files in a phone folder (`/sdcard/DCIM/Camera` by default, `--folder` for another) changed after
`--since`, leaving out hidden files (a camera writes `.pending-*` while it saves) and anything that is
not an image (`--all` keeps every file). A camera writes a burst over seconds or minutes, so it waits
until the newest file is `--quiet` seconds old (90 by default) by the phone's own clock, listing every
`--every` seconds for up to `--wait` seconds (0 lists once). `--pull` copies the files into a folder,
and `--sheet` arranges them on one picture with each file's name under it (it needs Pillow,
`pip install 'claude-human[sheet]'`), so an agent can pick the right photo from one look. It only
reads the phone (`find`, `stat` and `adb pull`). Nothing is tapped, moved or deleted. Exit 0 once a
settled burst is there, 2 when the wait ran out, 1 when the phone did not answer. In Python,
`android_files.newer` and `settled` answer the same question in one listing with no state kept
between calls, `wait_new` waits, `pull` copies and `contact_sheet` makes the picture.

## Typing at the lock screen and into password panels

The lock screen and SecurityAgent panels accept input only from real hardware. Synthetic key events, synthetic clicks and Screen Sharing input are all dropped there. Karabiner's DriverKit virtual HID keyboard is seen by macOS as a physical keyboard, so `vhid_type` can type where nothing else can.

```bash
claude-human unlock < password.txt       # type at the lock screen, then wait for the lock to clear
claude-human relock                      # sleep the display, then wait for the lock to set
claude-human keep-active --start 09:00 --end 19:00   # one pass: tap a bare Shift if today's window is open (run it every minute)
claude-human use-password                # a Touch ID panel: press Return to switch to the password field
claude-human approve < password.txt      # type into the password panel, then wait for it to close
```

```python
from claude_human import unlock

ok, detail = unlock.unlock(password)                       # (True, "Unlocked.")
ok, detail = unlock.approve(password, prompt_present=my_detector)
```

How it behaves.

- The password goes to the helper on stdin. There is no command line option for it, and it never goes into argv, the environment or a log. When stdin is a terminal, the command asks for it without echo.
- Nothing is typed unless the target is there. `unlock` returns at once when the Mac is not locked, and `approve` refuses when no password panel is on screen.
- The result is checked, not assumed. `unlock` watches the lock bit clear, `approve` watches the panel close, and `relock` watches the lock bit set.
- The first keys at a lock screen are often lost because the field has not taken focus yet, so `unlock` tries a second time. It stops after two tries, because each try is a real password entry and macOS adds a delay after several wrong ones.
- The helper clears the field first (Cmd+A, Backspace) so leftover text cannot join the password.
- On the macOS password panel, Return does not press OK, and a synthetic click never reaches it. Space presses the focused button, so `approve` types the password, Tab, Tab and Space. This needs Full Keyboard Access to be on (System Settings > Keyboard), so that Tab reaches buttons.
- The helper runs under `sudo -n`, because the Karabiner daemon's socket is only open to root. Give your user a sudo rule for the helper's path, or run it as root.

Please read [SECURITY.md](SECURITY.md) before you use this part. It types a password, and it should only ever do that on your own Mac.

## Running an app only at certain hours

`background_app` runs an app only at certain hours without getting in the way. It opens the app behind the other windows, and before a quit it tells whether the app is in a call.

```python
from claude_human import background_app

background_app.open_app("com.example.chat")                      # (True, "opened"), the front app keeps the keyboard
if background_app.holds_awake("com.example.chat") is False:      # None when it cannot be told
    background_app.ask_to_quit("com.example.chat")               # as its Quit menu does, never forced
```

## Answering a consent prompt

macOS asks "X wants access to control Y" the first time one program sends Apple Events to another,
and every such event hangs until a person answers. `claude-human consent` lists the prompts on
screen (with `--out` a picture and its words), and `consent allow` or `consent deny` presses the
button the person chose through the virtual keyboard, since synthetic clicks are ignored there.

Gatekeeper asks too, the first time an app downloaded from the Internet opens ('"X" is an app
downloaded from the Internet. Are you sure you want to open it?'). That prompt belongs to
CoreServicesUIAgent, and the app waits stopped, with no window, until someone answers it. It is listed
with the others, and `allow` presses "Open" and `deny` presses "Cancel" by their titles through the
Accessibility API. That needs a process with the Accessibility grant. The station has one, and answers
the front prompt when a master grant posts `{"type": "consent", "choice": "allow"}` to `/input`. Each
listed prompt carries the titles of its two buttons (`allow`, `deny`).

## Telling a person something

```bash
export CLAUDE_HUMAN_NTFY_TOKEN=tk_...            # read from the environment, never from an option
claude-human notify --url https://ntfy.example.org/alerts --title "Backup failed" --priority high "The nightly dump exited 1."
```

```python
from claude_human import notify

n = notify.from_env("https://ntfy.example.org/alerts")     # token or basic auth from the environment
ok, detail = n.notify("Backup failed", "The nightly dump exited 1.", priority="high",
                      link="myapp://task/42", tags=["warning"])
ok, messages = n.poll("10m")                                 # read back what the server holds
```

Every notifier returns `(ok, detail)` and never raises because the server was down or slow. `NtfyNotifier`, `FileNotifier` and `FirstThatWorks` (try each in order) all follow the `Notifier` protocol, so a program can swap one for another. `watch_sender` turns a notifier into the `send` argument of `claude_ops.watch.run_source`, so a scheduled watcher can tell a person instead of a Claude chat.

What it does for you.

- It publishes JSON, so titles and messages can hold any UTF-8 text. ntfy's header form encodes the title as latin-1 and fails on a Greek word or an emoji.
- It refuses a message whose click link, picture or button URL is on `localhost`, because the phone would open itself. Publishing to a server on `localhost` is fine.
- With `CLAUDE_HUMAN_NOTIFY_HOLD=1` set (in a test run, for example) it sends nothing and says so.
- `poll` turns `7d` into `168h`, because ntfy reads durations the Go way and has no day unit.

## Hearing that the machine itself has stopped

A machine that has stopped cannot say so, and when it also sends every message, its silence looks like a quiet day. `claude_human.outside_watch` runs on another machine that is always on (a Raspberry Pi is enough), asks the first one once a minute, and sends the message through an ntfy server of its own.

```json
{"answers": "https://main.example.org/v1/health",
 "alive": "192.0.2.10:22",
 "internet": ["192.0.2.53:443", "198.51.100.53:443"],
 "ntfy": "http://127.0.0.1:2586/alerts",
 "state": "/var/lib/outside-watch/state.json",
 "planned": "/var/lib/outside-watch/planned"}
```

```bash
export CLAUDE_HUMAN_NTFY_TOKEN=tk_...
python3 -m claude_human.outside_watch --config /etc/outside-watch.json          # runs until it is stopped
python3 -m claude_human.outside_watch --config /etc/outside-watch.json --once   # one look, printed
```

- One message comes after five minutes without an answer (`after_s`), and one when the machine is back, with how long it was away.
- When the machine still answers on its other door (`alive`), the message says that it runs and cannot send.
- Before a restart, write the time until which it may be away into the `planned` file (seconds since 1970). Until then nothing is said, and after it one sentence says that it takes longer.
- When none of the `internet` addresses answers, the watcher has no internet itself. It says nothing then, because it cannot know.
- A message that did not leave is tried again at the next look, and a restart of the watcher neither repeats a message nor forgets one.
- To try it, point `answers` at an address where nothing listens and set `after_s` to a minute.

## Asking a person to do something

When an assistant needs a person for a step it cannot do itself (approve a permission, sign in, plug a cable in), it opens a task. `claude_human.tasks` keeps one open task per capability and subject, tells the person once, and closes the task only when a check says the thing is done. Pressing "done" runs the check. It never closes the task by itself.

```bash
claude-human task open connect device://backup-disk --reason "The nightly backup needs its disk." \
    --steps "Connect the backup disk to the Mac with its USB cable and wait for it to appear in Finder." \
    -- test -d /Volumes/Backup
claude-human task list                  # the open tasks, with the chain each reader can show
claude-human task verify                # run every open task's check, close the ones that pass
claude-human task serve --port 8790     # the same tasks over HTTP on 127.0.0.1, with a bearer token
```

```python
from claude_human import notify, tasks

engine = tasks.TaskEngine(tasks.SqliteTaskStore(), notifier=notify.from_env(), link="myapp://task/{id}")
task_id, new = engine.request(
    "approve", "app://backup", "The backup needs Full Disk Access.", owner="backup-bot",
    steps="System Settings > Privacy & Security > Full Disk Access > enable Backup",
    verify=["/usr/local/bin/backup", "--check-access"],
    handoffs=[tasks.Handoff("url", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
                            "Open the settings")])
engine.verify_pending()                 # on a schedule
```

The check after `--` is a list of arguments and runs without a shell. A string in its place is refused. A check that is missing, fails to start or runs past its timeout counts as "not done". The task file is `~/.local/share/claude-human/tasks.db` unless `CLAUDE_HUMAN_TASKS_DB` names another. Whether a task is open is derived from its events, and the file refuses any edit of an event.

A handoff is one way to put the person in front of the thing (a link, a station window, plain steps). The reader says what it can show (`supports`) and where it runs (`platform`), the server orders the chain, and the steps are always the last entry when the reader can show words. The app renders `head`, the first entry that is not words.

Every part can be replaced. A program with its own records implements `TaskStore` (and `HandoffResolver`, `Authorizer` or `Verifier` when it needs to) and keeps the engine. `Authorizer.may_act` refusals are recorded before they are raised.

The server answers `GET /pending`, `GET /task/<id>`, `GET /history`, `GET /comments`, `POST /done/<id>`, `POST /open/<id>`, `POST /comment/<id>` and `POST /withdraw/<id>`, and refuses to listen on anything but a loopback address. Its token is `CLAUDE_HUMAN_TASKS_TOKEN`, or the file `~/.config/claude-human/tasks-token`, made with mode 0600 on first use.

A question about how something looks needs the picture beside it, and a path on the computer means nothing on a phone. `claude_human.tasks.pictures` copies a picture into a folder of its own, named by the SHA-256 of its content (`~/.local/share/claude-human/pictures`, or `CLAUDE_HUMAN_PICTURES`), and gives it back by that id as a `data:` URI a page can show as it is. `store(path)` reads the type from the file's first bytes (PNG, JPEG, GIF, WebP or HEIC), refuses anything else or anything over 25 MB, and on macOS shrinks a picture whose longer side is over 1600 pixels with `sips` (HEIC becomes JPEG). `data_uri(id)` takes only an id of that form, so a request cannot name a path outside the folder. `forget(id)` deletes a picture and the small copies made of it, and because a picture given twice is stored once, look first whether something else still shows it. `paths_in(text)` finds the existing pictures a text names by path, for a question that says "the picture is at ...".

## Reading tasks from an app

`client/` is the npm package `@drkostas/claude-human-client`, a typed client for `claude-human task serve`. The base URL and the token are passed in, and the app says what it can show and where it runs.

```ts
import { createTaskClient } from "@drkostas/claude-human-client";

const tasks = createTaskClient({ baseUrl: "https://tasks.example.org", token, supports: ["steps", "url"], platform: "android" });
const pending = await tasks.pending();            // each task with its ordered chain and head
const answer = await tasks.done(pending[0].intent); // runs the check, answers what it saw
```

It covers every route of the server (`pending`, `task`, `open`, `done`, `comment`, `withdraw`, `history`, `comments`, `health`). See [client/README.md](client/README.md).

[examples/expo-tasks](examples/expo-tasks) is a small Expo app built on the client and `@drkostas/expo-ntfy`, with a list of waiting tasks, a task page with the handoff chain and the "I've done it, check" button, and the history.

## Retiring an app so that nothing starts it again

Sometimes an app must stay stopped, for example a sync client that would undo the work of its replacement if it started again. Quitting it is not enough, because its launch daemon, its login item or its Finder extension starts it again. `claude_human.retire` does each step, reads it back, and keeps a record that undoes it.

```python
from claude_human import retire

app = "/Applications/Example.app"
steps = [
    retire.disable_service("daemon_disabled", "org.example.syncd", "system"),
    retire.unload_service("daemon_unloaded", "org.example.syncd", "/Library/LaunchDaemons/org.example.syncd.plist"),
    retire.quit_processes("daemon_quit", retire.under(app + "/"), restarted_by="daemon_unloaded"),
    retire.disable_extension("extension_disabled", "org.example.Sync.FinderExtension"),
    retire.disable_service("launcher_disabled", "org.example.Launcher", "gui"),
    retire.hold_app("app_held", app, "/path/to/held", "example"),
    retire.block_run("run_blocked", lambda: retire.held_copies("/path/to/held", "example", "Sync.app")[-1]),
]
records = retire.retire(steps)       # every step, each read back, as plain JSON
retire.undo(records)                 # later, from the records you kept
retire.state(steps)                  # what each step would find now, and nothing changes
```

What it does for you.

- Every step reads its own result back. A step whose command exits 0 but changes nothing is a failure, and one failed step never stops the others.
- The app is renamed into a dated folder on the same disk, as `Example.app.held`. It is never copied and never deleted, and a note beside it says until when it is meant to be kept. A hold folder on another disk is refused.
- Processes are quit by signal, TERM and then KILL after a grace period. KILL goes only to a pid the process list still shows. AppleScript is never used, because an app may refuse to quit and scripting it can raise a consent prompt for the person at the Mac.
- System domain commands run through `sudo -n`, which refuses instead of asking for a password.
- The undo brings the app back first, and enables every service before it loads any, because launchd refuses to load a disabled service. A step the retire found already done is left as it was, unless you say an earlier retire of yours did it (`done_before`). The undo never starts the app itself.

Every command goes through a `Host`, so a test passes a stand-in launchctl and process list and no real app is touched.

## One password manager session at a time

Bitwarden's `bw` keeps one session for the whole user account. A second `bw unlock` replaces the key of the first session, and `bw lock` ends every session. Two programs that each unlock, work and lock again break each other halfway. `claude_human.session_lock` lets only one of them hold a session at a time.

```python
from claude_human.session_lock import SessionLock, bw_session

lock = SessionLock("~/.local/state/example/bw-session.lock", label="the vault")
with bw_session(lock, read_password, act="nightly export", wait_s=300) as env:
    items = lock.run(["bw", "list", "items"], env=env, timeout=120).stdout
```

- The lock is an exclusive `flock` on a state file. The kernel releases it with the last descriptor of its process, so a holder that dies never blocks the next one.
- While held, the file names the holder with its pid, its act, its program and since when. A wait that runs out is refused with that holder named.
- Waiters are served in the order they came. A second take in the thread that already holds the lock is refused at once.
- `run` checks before each call that the lock file is still the one it locked, and names the running call in the lock. When a holder is killed in the middle of a call, the next holder waits for that call until its timeout and then ends it.
- `bw_session` reads the password only once the lock is held, gives it to `bw` through a pipe (never an argument, an environment variable or a file), sets `BW_NOINTERACTION`, and runs `bw lock` and releases the lock on every way out, an exception included.

The lock path, the queue file, the CLI and the messages are all arguments, so the same lock works for any CLI with one session per account. `lock.hold(act, wait_s)` gives the lock alone, for a program that opens its session in its own way.

## Over-the-air updates for an Expo app

An Expo app with `expo-updates` can take a new JavaScript bundle without a new APK. `claude_human.expo_updates` serves such updates from a folder under the Expo Updates protocol (version 1), signed, so no hosted service is needed.

```python
from claude_human import expo_updates as eu

sign = eu.openssl_signer(key_pem)          # RSA-SHA256 through openssl, the key on its standard input
eu.publish("dist", "store", platform="android", runtime_version=runtime, base_url="https://updates.example.org/updates",
           expo_client=public_config, sign=sign, certificate=certificate_pem)

status, headers, body = eu.manifest_response("store", platform="android", runtime_version=runtime)
status, headers, body = eu.asset_response("store", asset_hash)
```

- `publish` reads what `npx expo export` wrote, keeps each file under its base64url SHA-256, and keeps the manifest as the exact bytes a client is sent. It signs them once, checks the signature against the certificate the app carries before storing it, and only then names the update as the one offered for its runtime version. An update whose createdAt is not later than the offered one's is refused, since a client would never load it.
- The program that answers the app reads stored bytes only, so it never holds the private key. Nothing in an answer is made per request but the multipart boundary.
- The app names the manifest's address in `updates.url`, and `updates.codeSigningCertificate` and `updates.codeSigningMetadata` (`{"keyid": "main", "alg": "rsa-v1_5-sha256"}`) turn the signature check on. Such a client refuses a manifest with no signature or a wrong one, and keeps the bundle it has.
- A runtime version or a platform that is not a plain name is a 400, and an asset is answered only by a hash its bytes still have.
- `republish(store, platform, runtime, update_id, sign=..., certificate=...)` is how a bad bundle is rolled back. A client never loads an update older than the one it runs, nor one it already has, so naming the earlier update again would change nothing. This makes a new update from the earlier one's files, with a new id and a createdAt later than the update offered now. It checks the earlier update first (its manifest, every file by its hash, and its stored signature against the certificate), signs the new manifest once, checks that signature too, and only then names it as the one offered. A failed check stores nothing and leaves the offered one as it was. The same call goes forward again. `updates(store, platform, runtime)` lists what is stored, newest first.

## Phone notifications without Firebase

`js/` is the npm package `@drkostas/expo-ntfy`. It has a config plugin, the ntfy wire logic, and the Expo glue for notifications. See [js/README.md](js/README.md).

## What the Mac exposes

Two facts a settings change can quietly undo. `process.listening()` lists every TCP socket a process listens on, with the process and the address (`*` is every interface), so a receiver that came back on after an update shows up. Without `sudo=True` it lists only the user's own processes, since lsof cannot see another user's sockets. `wifi.known_networks()` reads the saved Wi-Fi networks (root only, through `sudo -n`) with how each is secured, and marks the ones anyone can join (`open`), which the Mac would join again by itself.

```python
from claude_human import process, wifi
exposed = [s for s in process.listening() or [] if s["address"] == "*" and s["port"] in (5000, 7000)]
open_networks = [n["ssid"] for n in wifi.known_networks() or [] if n["open"]]
```

And three ways to close them, each checked afterwards rather than assumed. `wifi.forget_open()` removes every saved open network and reads the list again (`left` is how many remain). `airplay.receiver_off()` writes the receiver's setting, tells ControlCenter, restarts it and waits until nothing listens on ports 5000 and 7000, because the setting can read off while the ports still answer. `firewall.turn_on(keep=...)` turns the application firewall on and adds and unblocks each program that must still accept connections (a VPN daemon, for example), then reads the state back. The first and the last need `sudo -n`.

```python
from claude_human import airplay, firewall, wifi
wifi.forget_open()                                     # {"forgot", "failed", "left"}
airplay.receiver_off()                                 # {"ok", "listening"}
firewall.turn_on(keep=("/usr/local/bin/tailscaled",))  # {"ok", "kept", "failed"}
```

## Whether a restart needs a person

A Mac that an agent reaches remotely must come back from a crash or an update with nobody at it. Two settings decide that. With FileVault on, a restart stops at the pre-boot unlock screen, with no network, until a person types the disk password at the keyboard. Without automatic login, it stops at the login window, with the user's launch agents not started and the login keychain closed. Both settings take the person's password to change, so `unattended` only reads them: `filevault_on()` from `fdesetup status`, `autologin_user()` from the login window's settings (world-readable, no sudo), `password_stored()` as the presence of the file macOS keeps the automatic login password in, and `read()` with the verdict `unattended`, which is `None` while any part is unknown, never `False`. `claude-human unattended` prints the same dict, so a planned restart can wait until it says yes.

```python
from claude_human import unattended
state = unattended.read()
if state["unattended"] is not True:
    print("a restart would wait for a person:", state["words"])
```

## What macOS needs

- Screen Recording for `sckshot.app` (fast capture), and for the process that lists windows (window titles and the fallback capture).
- Accessibility for the process that runs the station, so that its clicks and keys reach the Mac.

- Karabiner-Elements, with its driver extension allowed, for the virtual keyboard.
- Full Keyboard Access for `approve`.

macOS judges a process started by launchd by the binary that runs, so grant these to that interpreter and not only to your terminal.

A major macOS upgrade can reset these grants. Nothing can grant them again except a person in System Settings, which is how it should be.

## Claude Code skill

The package ships a Claude Code skill that teaches an agent how to use all of this safely. It covers building and signing the helpers, sending notifications and writing watchers, asking a person for a step with a task, the macOS grants and what resets them, the consent rules for typing a password, the Android delivery traps, and a catalogue of the failures behind each rule.

```bash
claude-human skill                      # writes ~/.claude/skills/claude-human/SKILL.md
claude-human skill --dir ./skills       # another skills folder
```

The same file is at [skill/SKILL.md](skill/SKILL.md) for anyone who uses only the npm package.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e '.[test,macos]'
.venv/bin/pytest
cd js && npm ci && npm test
cd client && npm ci && npm test
cd examples/expo-tasks && npm ci && npm run typecheck && npm test
```

The tests do not need any grant. They cover the argument parsing, the station server (run on a free port with a fake screen and a fake input sink), its input logic and recipe runner with a stand-in for Quartz, the path settings, the window and panel detection on recorded window lists, the typing logic with a fake helper, the notifier against a fake ntfy server in a thread, the task engine and its HTTP server against a temporary task file, the ntfy logic, the config plugin run against a fixture Android project, the task client against a fake `fetch` and against the real task server, the app retire and its undo against a stand-in launchctl, the session lock between threads and between real processes with a stand-in `bw`, and the example app's logic. On macOS one test also compiles `sckshot` without signing it.

## Related projects

- [claude-ops](https://github.com/drkostas/claude-ops) finds, starts and messages Claude Code chats, for people who run many of them on one machine.

## License

MIT
