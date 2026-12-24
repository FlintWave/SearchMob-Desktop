# Changelog

All notable changes to SearchMob Desktop are documented here. The version scheme is Ubuntu-style
`YY.MM.VV` and releases are tagged `vYY.MM.VV`.

## [Unreleased]

### Added
- **Automatic, verified updates.** Each release now carries a signed update manifest (Ed25519,
  minisign format). The app checks it against two compiled-in public keys, refuses downgrades,
  replays, tag mismatches, oversized or altered downloads. The macOS app and the per-user Windows
  install update with one click and a restart; Linux packages and per-machine Windows installs are
  verified and opened in the system installer; Flatpak and source installs keep the release-page
  link. New setting: "Install updates automatically" (off by default until releases are built
  from hash-locked dependencies), which installs and restarts only while the app is idle and in the
  background. A second copy of the app cannot start while an update installs, and quitting
  cancels a running download.

### Changed
- The update check now uses a fixed generic User-Agent (`SearchMob-Desktop`) and accepts only HTTPS
  to GitHub on every redirect, instead of the rotating browser User-Agent used for searches.

### Fixed
- Release builds: Briefcase is pinned and runs with `--no-input` (plus `--adhoc-sign` for deb and
  rpm), the macOS bundle keeps a cryptography release that has x86_64 wheels, the workflow runs once
  per tag instead of twice, and a tag that does not match the app version fails before building.
  This is what left the v26.11.02 release without installers. Installers are now built from
  hash-locked dependency files, Docker images are pinned by digest, the rpm is built on Fedora 44
  (41 reached end of life) and the Flatpak on the freedesktop 25.08 runtime.

## 26.07.02 — 2026-07-11

### Added
- **Instant answers, computed entirely on-device.** A calculator (`2+2`, `sqrt(9)*3`), unit
  conversions (`10 km to miles`, `72 f to c`), number-base conversions (`0xff in decimal`), and
  percentages (`15% of 80`) now show an answer card above the results, both in the app and on the
  served pages. Date- and phone-number-shaped input (`2020-2021`, `555-1234`) is guarded so the
  card never mis-fires, and nothing leaves the device.
- **!bangs.** `!w`, `!gh`, `!yt`, `!osm` and friends jump straight to that site's own search,
  resolved from a curated on-device table: the served `/search` redirects and the app opens your
  browser directly. Bang terms never enter the metasearch fan-out, and unknown tags
  (`!important css`) are left alone rather than hijacked.
- **Search-as-you-type on the served pages.** A keyboard-navigable suggestions dropdown (ARIA
  listbox) over the existing `/suggest` endpoint — debounced, same-origin only, and stale fetches
  are aborted. Pressing `/` focuses the search box.
- The served results page shows the **result count and elapsed time**, serves a **favicon**, and
  the category tabs, sort selector, and did-you-mean link now **carry the active vertical and
  sort** instead of silently resetting them. The engine-status diagnostic also renders on empty
  result pages, exactly when it is needed most.

### Security
- **Wikipedia summary thumbnails no longer leak searches to Wikimedia.** The browser used to fetch
  the thumbnail from Wikimedia directly, revealing your IP plus the searched entity via the image
  filename. Thumbnails are now re-served through a loopback `/img` proxy scoped to
  `upload.wikimedia.org` (image-only, size-capped), and the served pages' CSP tightens from
  `img-src https:` to `img-src 'self' data:` (plus `connect-src 'self'` for the suggestions
  dropdown).
- **One User-Agent per logical search.** Each search's HTTP client pins one identity for its whole
  conversation instead of re-rolling on every request (and every redirect hop); fresh searches
  still rotate, and the UA pool is refreshed. Per-host politeness spacing is now enforced
  process-wide (it previously did not exist on desktop), and a whole-call HTTP deadline stops a
  byte-trickling upstream from holding a search open for minutes.
- The OpenSearch descriptor now templates the **request's own Host** for network-mode visitors
  (so "add search engine" works off-device) and **never embeds the access token** — the
  descriptor is unauthenticated, and a token in it would hand access to anyone on the network who
  can fetch the file. Network-mode browsers present the token via headers or `?token=` instead.

### Fixed
- Vertical scoping no longer poisons engines that lack `site:`/`OR` syntax (Wikipedia, Marginalia,
  and Mwmbl now get the clean query while constraints stay locally enforced).
- Ranking and parsing fixes: http/https and mobile-host variants dedup into one result, blank
  titles backfill from other engines, domain rules resolve most-specific-first, day-first slash
  dates and `after:2024-3-1` parse.
- **A superseded search can no longer clobber a fresh one.** Results or errors arriving from an
  earlier, slower search are ignored, so stale results never replace fresh ones and a stale
  failure never flashes an error over results you are already reading. The search field also takes
  focus explicitly on launch.

## 26.07.01 — 2026-07-02

### Fixed
- **The About popup now opens wide enough to show all of its content.** Its opening width was
  fixed, so a larger text size (or a language with longer button labels) could make the widest
  row overflow and force a horizontal scrollbar. The width is now derived from the content and
  clamped to the screen.

### Added
- **Google-style search operators.** `"exact phrase"`, `-term`, `site:` / `-site:`, `intitle:`,
  `inurl:`, `filetype:` (or `ext:`), `before:` / `after:` dates, and `OR`. Operators the upstream
  engines understand are forwarded to them, and every structural filter is also enforced on your
  device over the merged results, so they behave consistently across engines, in the app and on
  the served pages. The served home page gains a collapsible operator cheat sheet, and relevance
  ranking no longer lets scoping clauses (like the verticals' internal `site:` groups) pollute the
  match score.

### Security
- **Cross-site request forgery fix for the served pages.** A literal `Origin: null`, which an
  attacker page can forge on a cross-site POST, was treated as same-origin; it is now rejected,
  and the server sends `Referrer-Policy: same-origin` so its own forms carry a real origin
  (cross-origin navigation still leaks nothing).
- Every served response now carries `Content-Security-Policy`, `Cache-Control: no-store`, and
  `Permissions-Policy` headers, so queries never persist in browser caches and no external
  script/style/frame can ever load.
- The network-mode access token is compared in constant time and can be sent via
  `Authorization: Bearer` or `X-SearchMob-Token` headers instead of only the `?token=` query
  parameter (which stays for OpenSearch templates but leaks into browser history).

### Changed
- **The served pages are restyled to Material 3**: elevated search bar with focus states, rounded
  cards, pill buttons, chip state layers, and theme-derived colors in every palette.

## 26.06.07 — 2026-06-19

### Fixed
- **Searching for a site or tool by name now keeps its official page on the first screen.** Two
  ranking steps could bury the official site even after it had been ranked first: the freshness
  blend was reordering by list position instead of the real relevance score, so a single dated page
  (a news story, an encyclopedia entry) could jump ahead of the undated official homepage; and the
  built-in low-quality filter, which is on by default, was sourced from community lists that include
  the official sites of many well-known companies and developer hubs, so those sites were quietly
  pushed down. Freshness now rides on top of the real score and can only reorder results of similar
  relevance, and a curated allowlist keeps well-known destinations out of the filter. All on-device,
  no new requests.

## 26.06.06 — 2026-06-10

### Fixed
- **Searching for a site or tool by name now surfaces its official page.** A query like a framework
  or library name that its official site spells with a dot (for example "three.js") was scored as if
  it did not match and sank below forum posts that happened to contain the bare word. SearchMob now
  bridges those spellings, and when your query names a result's own domain it lifts that result
  toward the top, so the official page leads instead of hiding several screens down. It is pure
  on-device string work and adds no new requests.
- **A scope that filters out every result no longer looks like a blank page.** When you apply a
  scope on the results page in a browser and it matches nothing, the page now tells you the scope
  hid the results and offers a one-click "Clear scope" to bring them back, instead of an empty page
  with no hint of what happened or how to undo it.
- **The update notification now appears without restarting.** The app checked for a new version only
  at launch, so if you left it open when a release came out you were never told. It now re-checks on
  a timer while it stays open (still about once a day, still opt-out), so the banner shows on its own.

## 26.06.05 — 2026-06-10

### Added
- **Quick links for films, music, books, and games.** When a search is about a film, musician,
  album, song, book, or video game, SearchMob now shows a row of canonical places to watch, listen,
  read, or play it, leading with free and open options (Bandcamp, Open Library, GOG, and the like)
  and the entity's Wikipedia article, and it nudges those platforms up in the results. It only
  recognizes media from the Wikipedia/Wikidata lookup the summary card already makes, so it adds no
  new requests; every link is built on your device. The nudge is bounded and your pin/raise/block
  rules still win. Turn the whole thing off in Settings.
- **See which search engines responded.** Each search now shows an unobtrusive "N of M engines
  responded" line, so when a result set looks thin you can tell whether an engine was simply quiet or
  actually failed (timed out or was blocked for your network) rather than guessing the engine is bad.
  Per-engine detail is a hover (app) or a click-to-expand (served page) away. It is computed entirely
  on your device, never stored or sent anywhere, and shown only to you, never to other people on your
  network.
- **SearchMob now speaks ten languages.** The whole interface translates into English, Chinese,
  Hindi, Spanish, Arabic, French, Bengali, Portuguese, Indonesian, and Urdu, in both the app and the
  served page. Pick your language in Settings; the app remembers it and, on first launch, follows
  your operating system's language. Arabic and Urdu lay out right-to-left. Choosing a language also
  tailors results to it (for the engines that support it), so a search in Spanish or Arabic leans
  toward results in that language rather than English. The served page additionally honours a
  visitor's browser language when you have not pinned one. Translating result pages themselves is not
  part of this; SearchMob translates its own interface and asks the engines for language-appropriate
  results.
- **A theme library with a font-size control.** Settings now offers a slate of themes (the original
  SearchMob Light/Dark plus GitHub, One Dark, Dracula, Tokyo Night, Catppuccin, Gruvbox, Nord, Rose
  Pine, and two high-contrast accessibility themes), on both the app and the served page. Pick which
  theme fills the light slot and which fills the dark slot; the quick toggle swaps between them. A
  Text size control raises or lowers the interface and result text in 2pt steps from a 12pt base, and
  the choices are remembered. Reused palettes are credited in `CREDITS.md`.
- **Inline scope tokens.** Add a `+name` word to a search to run that one query through a saved scope,
  for example `mechanical keyboards +research`. The token is matched by the scope name's first word
  (case-insensitive), applied to that search only, and stripped from the query; an unmatched `+word`
  is left alone as an ordinary term. Works on the command line and on the served `/search` and
  `/api/search` endpoints, without changing your saved scope selection.

### Changed
- **More results with infinite scroll.** Each search now keeps a larger ranked pool and reveals it a
  window at a time as you scroll, in the app and on the served page, without issuing a new search
  while pooled results remain.

### Fixed
- **Applying a scope or rule from the browser no longer throws away your results.** On a SearchMob
  search page in your browser, changing the scope (or blocking/raising/lowering/pinning a result's
  site) used to send you to the home page with an empty search box, losing the results you were
  looking at. It now returns you to the same search with the new ranking applied, so you keep your
  results instead of starting over.

## 26.06.04 — 2026-06-03

### Changed
- **More relevant results.** Ranking now scores how well each result actually matches your query, not
  just which engines returned it, so off-topic pages that happened to rank highly on one engine are
  pushed down. Results written in a different alphabet than your query (for example Cyrillic results
  for a Latin-script search) are demoted, in whatever language you search in. The adjustment only
  ever moves weaker or wrong-language results down; it never promotes keyword-stuffed pages over the
  results several engines agree on, and your pin/raise/lower/block rules still take precedence.

## 26.06.03 — 2026-06-03

### Fixed
- **The release link in the Settings "Check now" dialog is now an actual button.** When a newer
  version is found, the dialog shows an **Open release page** button that opens it in your default
  browser, instead of printing the URL as plain, unclickable text. The "could not reach GitHub"
  dialog gets the same button to the releases page.

## 26.06.02 — 2026-06-03

### Added
- **You now actually get told when an update is out.** When SearchMob is open and a newer release is
  available, it posts a system notification and shows a banner across the top of the window; the
  served search pages show the same banner (only to you, on this device, never to other people on
  your network). The check still runs about once a day through the privacy proxy and stays opt-out.
- **One-click update.** Clicking **Update** (in the banner or the notification) downloads the right
  installer for your OS, verifies it against the release's published SHA-256 checksums, and hands it
  to your system installer. On Linux, which ships several package formats, it opens the release page
  so you can pick the one you use. The web banner links straight to the release.

### Changed
- The **Settings** window is now constrained to a 4:3 aspect ratio.

## 26.06.01 — 2026-06-02

### Fixed
- **Setup wizard now opens centered over the main window** again, with a screen-centered fallback if
  the main window is not yet on screen, fixing a 26.06.00 regression where it could open off-center.
- **The "what's new" update prompt is no longer the first thing existing users see.** After an update
  that adds a new opt-in setting, the wizard now shows returning users **only** the new feature's page
  (with its toggle) so they can review and enable it, instead of replaying the whole first-run setup.
  New installs see the personalization opt-in as the **last** step of setup rather than an early one.

## 26.06.00 — 2026-06-01

### Added
- **Personalized ranking that learns from your clicks.** SearchMob can now quietly move the sites
  you tend to click higher, and it gets better the more you search. It learns on-device from a
  position-bias-resistant "clicked over skipped-above" signal, applies a bounded boost (so engine
  consensus stays primary and your pin/raise/lower/block rules always win), and includes exploration,
  a cold-start gate, and time decay so it never collapses result diversity or acts on weak evidence.
- **Opt-in, recommended, and honest about it.** The feature is off by default and offered as a
  recommended step in the setup wizard and a toggle on the **Result ranking** settings page. What it
  learns is encrypted in your vault, never leaves the device, and is never trained by, nor applied
  for, other people on your network. You can **export, import, and reset** the learned model; the
  export uses a portable format shared with the Android app, so you can back it up or move it between
  devices.
- **Learns from the served browser page too.** When you search from your browser through the local
  server, clicking a result trains the model the same way the in-app results do, through an
  owner-only redirect that only ever sends you to the result you clicked. People on your network get
  plain result links and never train or see your personalization.
- **Setup wizard re-appears once after a feature update.** Existing users see the wizard again (now
  framed as "What's new") when an update adds a step worth seeing, so new opt-in features are not
  hidden from people who already onboarded.

## 26.05.12 — 2026-05-31

### Changed
- **Settings dialog redesign.** The sections moved from a row of top tabs to a left-hand navigation
  column, and the API keys are now entered inline on the **Search engines** page: each key-requiring
  engine has its key field directly under its checkbox, grayed out until you check that engine. The
  standalone "API keys" section is gone.
- **Key-requiring engines are now unchecked by default.** The free engines stay on out of the box;
  Brave / Mojeek API / Kagi start off and are turned on when you add their key (they could never run
  without one anyway). Free engines are unaffected.

### Fixed
- Saving or clearing a **Kagi** key updated the right engine's status (previously it could update
  Mojeek's), now that each engine owns its inline field.

## 26.05.11 — 2026-05-31

### Changed
- **The MCP `web_search` tool now runs in a dedicated, hardened "agent" scope.** Results handed to a
  local AI agent always apply the AI-slop blocklist in *hide* mode (not just downrank), honor an
  optional user-curated `agent_safety_excludes` domain list, and have their titles/snippets stripped
  of control characters and length-capped, with non-`http(s)` links dropped. The agent scope is kept
  in the non-secret prefs (not the encrypted vault), so it still applies when a zero-knowledge
  passphrase keeps the headless MCP subprocess out of the vault. The user's search history is never
  read or recorded by the tool, and its description now states accurately that vault-backed
  personalization applies only when the vault is unlocked.

## 26.05.10 — 2026-05-31

### Added
- **MCP server** (`searchmob-desktop mcp`). Exposes the metasearch as a Model Context Protocol
  `web_search` tool over stdio so a local AI agent (Claude Desktop, IDE assistants) can run its web
  searches through SearchMob's private metasearch instead of a third-party search API. Opt-in and
  loopback/stdio only; the ready-to-paste client config is in Settings -> AI access.
- **Sample scopes are installed by default** (no "add them" step), and the scope selector is shown in
  the app and on the served home page before you run a search.
- **Link to the Android app** from the About dialog.

### Changed
- The URL tracker-stripping list now matches the Android app exactly (adds `gclsrc`, `msclkid`).

### Fixed
- **Accessibility of the served pages and the GUI.** Served pages declare `<html lang>`; search
  inputs and the Sort/Scope selects have accessible names / associated labels; the vertical bar is a
  labeled `nav` with `aria-current` on the active tab (no longer color-only) and a contrast-corrected
  active chip; a visible keyboard focus ring and `prefers-reduced-motion` support were added. The
  BYO API-key, trusted-hostname, and passphrase fields in Settings now have accessible names.
- The MCP `web_search` tool clamps the query length, matching the HTTP server.

## 26.05.09 — 2026-05-30

### Added
- **Settings in the browser.** The served results UI (the surface most searches happen on) now has
  its own Settings page, reachable from a link in the top bar and served even when only the
  background service is running. It mirrors the desktop Settings where it is safe to do so over the
  local connection: default sort, the AI-slop / low-quality filter mode, the Wikipedia summary card,
  and upstream autocomplete; full management of your per-domain rules; create / edit / delete and
  select **scopes** (lenses); **Goggles** import (paste or pick a file) and clear; and a view of your
  recent search history with a clear button. Every change is owner-only (only this computer can open
  or change it) and takes effect on the next search without restarting the server.

### Fixed
- **Results now open on a single click** in the app. The in-app results list previously needed a
  double-click, so a single click looked like nothing happened; it now opens on one click, matching
  the browser page (the right-click ranking menu and keyboard Enter are unchanged).
- **The background service actually runs now (and starts at boot).** The installed service never
  started: its command was built for a plain Python interpreter, but the packaged app is its own
  executable, so it exited immediately and the system retried it forever. The command is now correct
  for the packaged app, and installing the service also enables systemd "lingering" so it starts
  with the system rather than only after you log in. This is what makes searching work with the app
  window closed.
- **The app and the background service no longer fight over the port.** When the service is already
  running, opening the app now detects and reuses it instead of trying to start a second server on
  the same port (which failed). The window shows it is using the background service, and closing the
  window leaves search running.

## 26.05.08 — 2026-05-29

### Added
- **Light/dark toggle on the main window**, next to the search box (a sun/moon button), mirroring
  the served page. It flips and persists the theme without opening Settings.

### Changed
- **The local AI answer now streams.** The answer appears token by token as the model produces it,
  instead of waiting (and looking stalled) until the whole answer is finished. This matters for
  larger local models that take a while to begin replying; you now see it fill in live, and a
  slow-but-progressing generation is never cut off by a timeout.

### Fixed
- **The local server now starts on launch**, so SearchMob is reachable (and usable as your browser's
  search engine) the moment the app opens, without starting it by hand.
- **Local AI was easy to leave inert.** The Local AI settings tab is now a single Model dropdown
  ("Off" plus every model found on this machine): picking a model turns the answer box on, so a
  chosen model is never silently disabled. Models are detected automatically when you open the tab.
- **Result scope (lens) selector** is now available on the main window next to the Sort control, not
  just on the served page; it appears once you have at least one saved lens.
- **Zero-knowledge passphrase setup** no longer fails with "the vault is not unlocked" when the OS
  keyring's availability changed since the vault was created. Unlock now tries every key-encryption
  key the vault could have been wrapped with (OS keyring and the on-disk fallback).
- **The first-run wizard opens centered over the main window** instead of in a screen corner.

### Added
- **Result sorting (freshest by date + relevance).** A new Sort control (in the app and on the
  served page) offers **Freshest + Relevant** (default), **Date** (newest first), and **Relevance**.
  Dates are extracted best-effort from each result's snippet/title ("3 days ago", "May 28, 2026",
  ISO, ...) with guards against future-date junk and bare years; the default blend gives recent
  results a boost while keeping undated results at full relevance standing (so evergreen searches
  look unchanged), and leans harder into freshness for obviously time-sensitive queries (release
  date, latest, score, a current/next year). The choice persists in the app and is a `?sort=` URL
  param on the served page.
- **AI-slop / low-quality content filter.** Results from a bundled, CC0-licensed list of
  AI-content-farm and low-quality domains can be downranked or hidden, entirely on-device (no query
  leaves the machine for filtering). Three modes in Settings -> Result ranking: **Downrank**
  (default, on), **Hide**, and **Off**. The filter runs after your own per-domain rules and goggles,
  so an explicit rule always wins and you can rescue a false positive by setting that domain to
  Normal or Raise.
- **Search verticals (category tabs).** A row of categories above the results: **Web** (default),
  **News**, **Forums**, and **Academic**. Each is a scoped search over the same engines (a `site:`
  filter the engines understand) plus a sensible default sort, so no new service ever sees your
  query and no API key is involved. News favors recent major outlets; Forums covers discussion
  sites; Academic covers scholarly sources. Available in the app and on the served page (`?vertical=`).
- **Optional local-AI answer box.** When you have a language-model server running on this computer
  (**Ollama** on port 11434 or **LM Studio** on port 1234), the app can show a short, cited answer
  above the results, summarizing your own results. It is off by default, only appears once you enable
  it and detect a local model in Settings -> Local AI, and **never touches the network** - it talks
  only to the loopback model server and nowhere else.

## 26.05.05 — 2026-05-29

### Added
- **Contextual Wikipedia summary box.** For entity-like queries, a short knowledge-panel card from
  the related Wikipedia article now appears above the results, both **in the app** and on the
  **served page**, with the title, description, lead extract, and a link. Fail-soft and
  confidence-gated (no box for questions, navigational input, disambiguation, or low-confidence
  matches); adds at most one extra request to Wikipedia through the privacy proxy. Toggle in
  Settings -> Suggestions.
- **First-run setup wizard.** On first launch the desktop app now walks you through a short,
  skippable guide (Welcome, privacy, making SearchMob your browser's search engine, and - where
  available - running it as a background service), mirroring the Android onboarding. It is OS-aware:
  the background-service step only appears on platforms that support one and names that platform's
  actual mechanism (systemd / launchd / scheduled task). Re-runnable any time from Settings ->
  Device setup -> "Run the setup guide again".

## 26.05.04 — 2026-05-29

### Added
- **Run SearchMob as a background service (Linux, macOS, Windows).** Settings -> Device setup ->
  "Run in the background" installs a per-user service that runs the local search server headless, so
  the browser can use SearchMob even when the app window is closed: a systemd user unit on Linux, a
  launchd LaunchAgent on macOS, and a logon Scheduled Task on Windows (no admin rights needed).
  Install / reinstall / stop-and-remove from the UI; the service binds the same address as the
  in-app server (loopback, or the network address when network mode is on). The app still opens the
  GUI on a normal launch; this is opt-in.
- **Personalization controls in the browser (served UI).** The results page the browser sees now
  has the same scope/ranking tools as the app: per-result **Block / Lower / Raise / Pin** by domain
  and a **scope (lens) selector**. Edits persist to the encrypted vault and apply on the next search
  (the server reads rules live, no restart). The editing routes are **loopback-only** - a device
  reaching the server over the network can search but cannot change the owner's rules - and are
  same-origin guarded against CSRF.
- **Use a hostname instead of an IP for browser setup.** The setup URLs now show `localhost` for
  the normal loopback case. In network mode you can add trusted hostnames (Settings -> Network),
  e.g. a Tailscale MagicDNS or mDNS `<host>.local` name, and the server accepts them in the
  Host-header allowlist; the machine's own hostname is accepted automatically. Reaching the server
  by IP still works. The browser-setup launcher also now includes the network access token when
  opened from the main window (previously only the Settings entry did).

### Changed
- **Copying a URL in the browser-setup wizard no longer pops a modal.** Instead the field flashes
  a green outline with a checkmark that fades out over it, so the confirmation does not interrupt.

### Fixed
- **Fixed a crash when using "Check for updates" (and other background actions).** Background
  workers (the update check, in-app searches) are `QRunnable`s whose signal carrier was only held by
  a local variable; once the handler returned, Python could garbage-collect the worker while its
  pool thread was still running, so the cross-thread result delivery hit freed memory and the app
  vanished - most reliably when the button was clicked rapidly. Workers are now retained until their
  result is delivered, and the "Check now" button is disabled while a check is in flight.
- **Result links are now stripped of tracking parameters before you click them.** The tracker
  list (`utm_*`, `fbclid`, `gclid`, `mc_cid`, `igshid`, `ref`, ...) was only applied to the dedup
  key; the displayed link kept the raw upstream URL. The aggregator now surfaces a cleaned URL, so
  in-app, CLI, and served-page links all drop trackers (functional query params are preserved).
- **Browser-setup wizard now uses the `%s` search-term placeholder** that Firefox-family and
  Chromium "add a search engine" dialogs expect. Pasting the old `{searchTerms}` form into
  LibreWolf/Firefox failed with "Try including %s in place of the search term". The `{searchTerms}`
  form is still served in the OpenSearch descriptor for the easier auto-detect path, which the
  wizard now recommends first.

## 26.05.03 — 2026-05-29

### Fixed
- **Desktop app now opens the GUI when launched from the app menu / installer.** The packaged app
  runs `python -m searchmob_desktop`, whose entry point previously invoked the CLI and exited with
  the help text, so a desktop launch showed no window. The package entry point now opens the GUI
  when run with no arguments (and still defers to the CLI when given subcommands, so
  `python -m searchmob_desktop search ...` keeps working). The `searchmob-desktop` console script
  is unchanged.

## 26.05.02 — 2026-05-29

### Added
- **Native Linux installers**: `.deb` (Debian/Ubuntu), `.rpm` (Fedora/RHEL), and a Flatpak bundle,
  built with Briefcase's `linux system`/`flatpak` backends. (The AppImage target, which never built
  reliably for a PySide app, is gone.)
- **Network-mode access token**: when the server is bound to a non-loopback address, requests from
  other devices must carry a per-install token (loopback is exempt). The token is minted when you
  enable network mode and baked into the browser-setup and OpenSearch URLs.

### Security
- **Host-header allowlist** on the local server (DNS-rebinding defense): only loopback, the bound
  host, and (under a wildcard bind) IP-literal hosts are accepted.
- Added a pinned `requirements.lock` constraints file for more reproducible builds.

## 26.05.01 — 2026-05-29

A large feature release bringing the desktop app to parity with the Android app, plus a security
and legal-compliance hardening pass.

### Added
- **Modern UI + tray.** A cleaner, COSMIC-leaning light/dark interface with card-style results and
  a friendly empty state; the window minimizes to the system tray instead of quitting.
- **Kagi API engine** (bring-your-own key). BYO keys (Brave / Mojeek / Kagi) are now resolved from
  the encrypted vault first, then the matching environment variable — keys saved in Settings
  actually take effect (previously env-var only).
- **Search history**: an in-app viewer with delete / clear, JSON export & import (interoperable
  with the Android app) for moving to a new device, and a 30-day TTL. When enabled and a vault is
  available, history persists encrypted on disk (SQLCipher); otherwise it is per-session.
- **On-device "did you mean"**: a fully offline spell / similar-sounding corrector (Double
  Metaphone + edit distance over a bundled word list, augmented by your own history). Surfaced as a
  banner in the app and on the served results page; no query leaves the device for this.
- **Result personalization ("filter bubbles")**: block / lower / raise / pin by domain (right-click
  a result), saved **scopes** (domain/keyword filters) with a set of ready-to-use samples, and
  imported Brave Goggles-format rules. Rules live in the encrypted vault and apply on-device to both
  the in-app and browser results.
- **Network mode (Phase 7)**: opt-in LAN/Tailscale binding behind a warning gate, with the privacy
  guard that local search-history suggestions are never served to other devices on the network.

### Changed
- README updated from "scaffold" to feature-complete alpha; user-facing "lenses" → "scopes".
- Double Metaphone is now vendored (BSD) instead of depending on the sdist-only `metaphone`
  package, so the macOS/Windows installers build from wheels cleanly.
- Release installers are Windows `.msi` and macOS `.dmg`; the Linux AppImage was dropped (Briefcase
  AppImage is unreliable for PySide). Linux users install via `pipx` for now.

### Security
- Engine responses are size-bounded (streamed, capped) so a hostile upstream can't exhaust memory;
  the HTTP client ignores proxy/SSLKEYLOG environment variables.
- The local server sends `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and
  `X-Frame-Options: DENY`, and result links carry `rel="noopener noreferrer"` — clicking a result
  no longer leaks the query as a Referer.
- Imported goggle / ranking / history files are size-capped; the bundled dictionary is decompressed
  with a ceiling; `prefs.json`, the vault metadata, and the encrypted prefs blob are written `0600`.

### Legal / licensing
- The bundled dictionary NOTICE now correctly attributes the word-frequency data as CC BY-SA 4.0.
- Added a trademark / non-affiliation disclaimer (About + README) and a note that Brave's Search
  API terms prohibit caching results when history is enabled with a Brave key.

## 26.05.00 — 2026-05

- First desktop release: metasearch engine adapters + privacy proxy, the local HTTP server with the
  OpenSearch descriptor and suggestions endpoint, encrypted storage (AES-GCM + Argon2id + SQLCipher
  + OS keyring), settings / suggestions / GitHub update check, the PySide6 GUI, and Briefcase native
  installers (Windows `.msi`, macOS `.dmg`, Linux AppImage).
