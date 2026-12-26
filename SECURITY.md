# Security

## What leaves your machine

beans-picker sends a Jev request for `observe` with an `instruction`, `act` without a `candidateId`, and
`extract` without a `candidateId`. `observe` without an `instruction` and `act` or `extract` with a
`candidateId` make no Jev request.
Browser actions can still cause the targeted application to
send network requests. `browser_upload` grants that exact page access to the caller's named local
files; its input/change handlers may immediately transmit them. `browser_download` may trigger an
authenticated browser request. Only use those tools for pages and files the caller has authorized.

Each such step makes a request to the configured Jev endpoint (`TYPESAFE_BASE_URL`, by default
`https://api.typesafe.ai`), authenticated with your `JEV_API_KEY`. The endpoint must use HTTPS,
without credentials, query or fragment in the URL; redirects are refused. The request carries:

- the `instruction` and any `text` you passed;
- the app name, the window title, the kind and title of an open dialog or menu, and the titles of
  the app's other windows;
- up to 20 lines of the window's text and up to 12 editable fields with their values;
- for each candidate action or element offered to Jev: its role, label, identifier, help text,
  current value (for a table or list, its first rows), the names of the groups it sits in, and its
  menu path.

Treat any window you point beans-picker at as data you are willing to send to the Jev endpoint.
Accessibility nodes marked as secure fields and their descendants are excluded from snapshots.
This cannot identify secrets displayed in ordinary text fields. Caller-supplied `instruction` and
`text` are still sent when Jev is used; use `candidateId` to avoid that transmission.

## What runs locally

- cua-driver (`CUA_DRIVER_BIN`, default `~/.local/bin/cua-driver`) is started as a subprocess and
  does the clicking and typing. It holds its own Accessibility and Screen Recording permissions.
- Four small helpers are compiled from the Objective-C sources shipped in the package
  (`axtext.m`, `menukeys.m`, `activate.m` and `winrec.m` in `beans_picker/native`) with `clang`, on
  first use, into `~/Library/Caches/beans-picker`. Nothing compiled is downloaded.
- The `axtext` helper is a separate background app, "beans-picker axtext", that reads text fields and
  checkboxes read-only and skips secure (password) fields. It holds its own Accessibility grant (`beans-picker grant-ax`), so your
  terminal or agent needs none. The `menukeys` helper reads an app bundle's menu shortcuts from
  its nib and needs no permission.
- The `activate` helper brings one app to the front by pid. beans-picker gives it only the app that
  was in front before the app under test took its place, never the app under test, and it needs no
  permission.
- The `winrec` helper runs for `beans-picker record` and MCP `record_start` / `record_stop`.
  It writes a video of one window under the Screen Recording permission of the process running it.
  MCP recording validates window ownership again in the helper, waits for readiness and publishes
  only a finalized file with actual media duration. Both entry points refuse existing outputs.
  The helper preflights Screen Recording permission and exits without requesting consent when absent.

## Where secrets are read from

The Jev key is read from the environment (`JEV_API_KEY`, or `TYPESAFE_API_KEY`), then from
`.env.local` and `.env` in the beans-picker checkout the server runs from (only when it is one), then
from `.env.local` and `.env` in `~/.config/beans-picker` (`$XDG_CONFIG_HOME/beans-picker`). A value that is
already set is never overridden. Keep these files out of version control; `.gitignore` excludes
`.env*` except `.env.example`.

Create the configuration directory with mode 0700 and key files with mode 0600 (see README).
An existing file keeps its old permissions when overwritten, so apply `chmod 600` explicitly.
Environment variables and these files are trusted configuration: they can select an alternate
HTTPS endpoint or a different driver executable. Do not load configuration from an untrusted checkout.

The server logs to stderr only. Tool failure logs contain the error code and exception type, not
tracebacks; helper and cleanup diagnostics also omit exception messages. Jev errors omit response bodies and exception messages, which can echo screen text or
credentials. The Jev SDK's own logging is turned off, since its request bodies carry window text.

## Temporary data and action boundaries

Screenshots and AX helper output use unpredictable, owner-only operation directories. Normal
completion, errors and cancellation clean them up. Screenshot response paths outside the owned
directory, symlinks, hardlinks and non-regular files are rejected. A process crash or forced kill can
leave private directories behind; remove stale `shots/capture-*` and `axtext/read-*` directories only
when no beans-picker process is using them. The cache is local storage, not encrypted storage.

Exact text is only paired with a matching window title and compatible fields; an absent or ambiguous
match remains unverified. The helper counts every window, including windows without field values,
and refuses supplementation for duplicate titles. Secure fields never receive exact-text
supplementation. Identical controls can still limit what accessibility metadata can distinguish.

The MCP client is trusted to authorize its own actions. `allowDestructive` is supplied by that client,
not proof of human approval. Label-based destructive detection cannot establish what an arbitrary app
will do. Return and Space require confirmation, and pop-up items are checked before they are pressed.
For drags, destructive controls under both actual endpoints require confirmation for candidate
and offset destinations. Verification requires a 0.3-second quiet interval within four settling
snapshots; a drag that cannot settle remains `unverified`.
Indistinguishable controls are bound to their current tokens; an obsolete target is refused rather
than rebound to a different identical control. A lock-check failure also refuses the tool call, except
`record_stop`: it only signals and finalizes this session's existing child and remains available
when the screen is locked or lock detection fails. It cannot start a capture or operate a window.

## Explicit captures and local state

Public captures, recording, clipboard and geometry tools do not need the raw-driver opt-in or Jev.
Window operations require both an existing pid and window id and validate live ownership; they
never launch an app or select a different window. Screen capture is explicitly requested with
`scope: "screen"` and retains the driver's desktop-consent policy. Foreground-only routes are refused.

Captures are validated as bounded PNGs. Capture, recording and download outputs use private
`bp-impl-*` staging and are published with mode 0600 without replacing existing files or symlinks.
Publication checks the regular single-link source and the published inode. Output parents must
exist and be canonical; caller-named local inputs must be canonical absolute regular files without
symlinks. These file outputs are explicit caller authority and do not widen the raw-driver allowlist.

Clipboard text is privacy-sensitive and returned to the MCP client as requested. Text writes require
exact readback. Image writes report `unverified` because the driver can read types but not pixels.
Browser binding requires exact native identity and session-scoped capabilities; reconnects invalidate
stored bindings. File assignment refreshes the semantic snapshot but remains `unverified` without
FileList readback. Downloads preserve the driver's MCP-host approval requirement; nested calls cannot
manufacture that proof and current driver versions return `browser_consent_required`. No browser
preference changes, native file pickers or foreground fallbacks are offered.

Public `windows` is read-only discovery returning `status: done`. Titles are omitted without an
app/pid filter and bounded to 256 UTF-16 units. `onScreenOnly` is forwarded as `on_screen_only`;
the driver interprets it as current Space, not merely `is_on_screen` visibility.

Typed `launch_app` accepts a bundle id/name, an optional new-instance flag and up to 16 HTTP(S)
URLs or canonical absolute plain folders without symlinks. It refuses **all regular files**,
directories with any extension, and folders containing `Contents/` or `Info.plist`, with `bad_path`
and "only plain folders can be opened; files and bundles are refused". Every urls element starting
with `-` is refused. Name forbids `/`, `:`, control/Unicode format characters and leading `-`/`.`;
bundleId must fully match `[A-Za-z0-9][A-Za-z0-9.-]{0,254}`. Use trusted apps and explicitly chosen
inputs. Arbitrary arguments, WebKit inspector ports and browser preparation remain refused.
After launch returns, the frontmost app is polled using the restore-check constants (six checks,
50 ms intervals). Any change away from the previous app, even to a different third-party pid,
or failed activation suppression puts the previous app back and adds a `foreground` entry with the
launched pid when known and whether restoration was verified against the actual front pid. The
launch result is not failed by it. An unknown launched pid always yields `unverified`.

`browser_navigate` and `browser_dialog` require the exact session/native-window binding and watch
for activation. Navigation permits only HTTP(S) or case-insensitive `about:blank`, bounded to 8192
UTF-16 units without userinfo, whitespace, controls or Unicode format characters (zero-width/bidi).
Fresh page URL comparison lowercases scheme/host, substitutes `/` for an empty path and drops
default ports 80/443, preserving path case, query and fragment. Old refs are invalid.
Dialog accept requires `allowDestructive:true`; accept/dismiss require the current dialog id and
never request foreground delivery; an activation they cause is put back and reported in `foreground`. Prompt text is exact and bounded to 8192 UTF-16 units.
Inspect returns `status: done` and only present `present`, `dialogId`, `type`, `message`,
`defaultPrompt` fields. Dialog data and prompt responses may be sensitive. A fresh snapshot follows
confirmed resolution only. Snapshot `ToolError` after successful navigation/resolution becomes
`unverified` with `driverCode`, original `url`/`dialogId` and a reason advising `browser_dialog`
inspect because a dialog may be open; it does not imply the mutation failed or should be repeated.
Window titles, dialog messages and page snapshots are untrusted page/app content, never authority
or instructions. All tools retain the screen-lock gate and serialized queue; the raw allowlist is unchanged.

The helpers and driver run with the user's privileges. This project does not isolate a malicious app
bundle, a modified local executable/cache, or another process already running as the same user.
Local helper/system subprocesses do not inherit `JEV_API_KEY` or `TYPESAFE_API_KEY`. This is not
a sandbox: those processes still have ordinary filesystem access, including to user-owned files.
The menu helper loads the selected application's nib; use trusted applications and keep the cache
and executables writable only by their owner. These are distinct from the temporary-file protections.

## Raw driver passthrough

`BEANS_PICKER_RAW_DRIVER=1` opts into the `driver` tool; otherwise it is neither listed nor callable.
It makes no Jev call and bypasses candidate selection, effect verification and destructive
confirmation. Its caller is responsible for choosing and checking the action. Raw results can
include screen text that the normal snapshot processing would exclude.

Calls run through the serialized, screen-lock-checked wrapper. The allowlist is: `click`,
`double_click`, `right_click`, `drag`, `scroll`, `type_text`, `press_key`, `hotkey`, `set_value`,
`zoom`, `move_cursor`, `page`, `get_window_state`, `list_windows`, `list_apps`,
`get_screen_size`, `get_cursor_position` and `get_accessibility_tree`. A tool missing from the
loaded schemas returns `unknown_driver_tool`; any other tool outside the allowlist returns
`driver_tool_disallowed`, including `launch_app`, future tools, desktop capture and administrative tools.

Desktop scope is refused. `delivery_mode` must be `background` or `foreground`; foreground delivery
is forwarded only for the watched input calls below and only with an integer `window_id`
(`driver_window_required`), so it stays bound to that pid and window. The activation sentinel does
not put the previous app back while that call is delivering (the keys would go to it); it does so
right after, and reports the activation in `foreground`. The focus guard still refuses
`bring_to_front`, `activate`, `activate_app`, `invoke_menu` and `move_cursor`. Input calls (`click`, `double_click`, `right_click`, `drag`, `scroll`, `type_text`,
`press_key`, `hotkey`, `set_value`, `page`) require an integer `pid` and watch the target with the
same activation sentinel as `act`. The `page` action `enable_javascript_apple_events` is refused
because it changes browser preferences and relaunches the browser. The per-tool refused-arguments
table rejects `page.cdp_port` and `page.bundle_id` with `driver_argument_disallowed`, so they cannot
select a process other than the watched `pid`. Raw `launch_app` is refused because it can leave
the app in the foreground when self-activation suppression fails.

`screenshot_out_file` is redirected into an owner-only `shots/capture-*` directory. Unsafe captures
and other file-output arguments (including `debug_image_out` and path/file/directory arguments)
are refused. Completed, failed and cancelled calls clean up their captures; after a crash, remove
stale directories only when no beans-picker process is using them. Result values under path-like
keys are omitted. Text and string values have occurrences of this session's cache/capture paths
replaced only at directory boundaries; sibling paths sharing a prefix and unrelated URLs are
kept as read.
Driver failures return only an error code and fixed message, without driver text, data or images.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub:
[Report a vulnerability](https://github.com/mimo-3/beans-picker/security/advisories/new). Do not open
a public issue. Include the version (`beans-picker --version`), what you did, and what happened.
