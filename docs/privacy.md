# Privacy and provider setup

VelaTrace has no backend and no telemetry. It is not offline-only: it goes online for the features below, each of which you turn on or click yourself, and this is the full list. Without a connection everything else keeps working.

- **Optional AI provider calls** (**Explain with AI**): go only to the HTTPS endpoint you configure, using your own API key.
- **Optional JLCPCB parts-list download** (BOM Basic/Extended hints): a one-off download of a public CSV from a third-party GitHub Pages site, which can see your IP address and user agent. See [BOM](bom.md) for sources and licence status.
- **Optional provider-side search** (for example Groq search, which uses Tavily): processed by the provider and its search services outside the plugin, under their terms.
- **Optional update check**: one plain `GET` to `api.github.com` for VelaTrace's public releases list. Automatic checks are off until you say yes once; see [Update check](#update-check-optional).
- **Update** (only when you click it and confirm): downloads the new release from GitHub and installs it; see [Update](#update-only-when-you-click).
- **Star button** (only when you click it): opens `https://github.com/F-Blaze/VelaTrace` in your browser. VelaTrace itself sends nothing and does not know whether you starred it.
- **Installation downloads** (the plugin source and Python packages) are separate from runtime activity.

VelaTrace connects to KiCad through local IPC. Routing (Vela-routing) runs inside the plugin's own Python process and makes no network requests.

**Check design** runs entirely on this computer: it reads KiCad over local IPC or a saved file and sends nothing anywhere. Only the optional **Explain with AI** step contacts a provider.

Before the first AI analysis, a notice identifies the provider and endpoint and explains that component fields, connectivity, your description and corrections are sent with your key. Gemini token-count requests also send the actual prompt. Avoid confidential/NDA designs unless you trust that provider. Declining prevents analysis; a changed endpoint, protocol, enabled-search setting or notice version requires fresh acceptance. The notice precedes inference, token counting, classification and pricing.

Keys can be entered in Setup or supplied through `VELATRACE_API_KEY`. VelaTrace keeps keys in process memory, hides them in settings representations, and does not write them to its configuration, router arguments or logs. Keys inherited from the environment are removed from the local-tool child environments. Your shell or operating system may retain environment configuration you create independently.

## Choosing a provider

Groq or Gemini offer free tiers suitable for trying VelaTrace, subject to available models, quotas, region and account terms. Choose an exact currently available model; free access and search availability are not guaranteed. [Groq billing FAQ](https://console.groq.com/docs/billing-faqs), [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing).

Gemini's free tier may use your prompts to improve their models; Groq's free tier does not make this claim.

Policy review: **2026-09-22**. Google's unpaid-service terms allow product/model improvement and human review of inputs and outputs. API access through a project with active billing receives paid-service data terms; those exclude product improvement from prompts/responses, but other retention still applies. Google Search grounding separately retains prompts, context and output for 30 days for its operation, debugging and testing. Read the applicable account and regional terms before sending a design. [Gemini API terms](https://ai.google.dev/gemini-api/terms).

Groq documents default non-retention of inference inputs/outputs, with exceptions for reliability and abuse investigations that can retain data for up to 30 days (or longer if legally required). Usage metadata is retained. Its data controls offer zero data retention; do not confuse the plugin's lack of telemetry with the provider collecting none. [Groq data policy](https://console.groq.com/docs/your-data).

Groq's built-in web search uses Tavily, so enabling search adds provider-side processing beyond ordinary inference. See Groq's documentation for its built-in web search. Groq's Compound Mini page records its decommissioning on September 21, 2026; do not configure that retired model. [Compound Mini status](https://console.groq.com/docs/compound/systems/compound-mini).

## Gemini pricing limitation

Gemini analysis and exact token counting are supported, but **Gemini web search is disabled in this build**. Google's grounding terms require associated Search Suggestions with grounded results, and its documentation describes the supplied display metadata. VelaTrace's structured pricing cards do not yet implement that presentation. Even if search is requested in configuration, pricing estimates report zero searches and zero API calls and use local illustrative amounts. Direct Gemini search/count requests are refused before network access. No provider HTML or remote assets are rendered. [Google grounding documentation](https://ai.google.dev/gemini-api/docs/google-search), [grounding terms](https://ai.google.dev/gemini-api/terms#grounding-with-google-search).

## Local files and resetting consent

The local config folder shown in Setup (the platform's Qt `AppConfigLocation`) contains `privacy-consent.json`, universal constraints and `settings.json`. Settings retain tool paths and provider choices, never the API key. Consent stores only the notice version and endpoint/protocol/search acknowledgment hashes, never keys, prompts or board data. Delete `privacy-consent.json` to require disclosure again; an unreadable or malformed file blocks analysis with a visible error. Consent and constraint writes are atomic. Settings persistence is best-effort; a malformed settings file is ignored on startup.

Board data **is** saved locally for write safety. Before every live board mutation, `.velatrace/backups` beside the board holds saved/live recovery copies and transaction journals. The newest 20 backups per board keep their board and project copies; older ones keep only their small journal files. They may contain confidential design information. A record of which temporary graphics VelaTrace drew is kept in the application config folder (`journals`), not in the project. Candidate board files use temporary directories under that backups folder. KiCad CLI DRC JSON reports use the operating system temporary folder. Router DSN/SES work files use temporary directories under the application config folder's `router-work`; normal completion cleans them up. A crash may leave temporary files; stale VelaTrace temporary settings folders older than a day are removed at the next start. Router output is bounded and retained only in memory during the launch. Inspect and remove obsolete backups or abandoned temporary directories yourself after verifying recovery is no longer needed; VelaTrace never uploads them automatically.

Missing/invalid keys, unavailable providers and exhausted quotas produce visible errors. A failed pricing search uses a clearly marked local estimate and displays its failure count and sanitized reason above the cards. Privacy boundary tests are offline. Earlier consented synthetic Groq calls are recorded in [review notes](internal/REVIEW_2026_09_26.md); those calls did not establish exact tokenizer parity or complete provider acceptance.

## JLCPCB catalogue, live stock and footprint lookup (optional)

Two buttons in the **JLCPCB…** window and **Run heavy checks** use the network; none runs unless you click it and confirm, and they work without an account or key (DigiKey is optional and uses your own). Details and sources: [jlcpcb.md](jlcpcb.md).

- **Download catalogue…** contacts `bouni.github.io` (GitHub Pages of the kicad-jlcpcb-tools project): one small `GET` for the chunk count, one `HEAD` per chunk to show the size before anything is downloaded, then one `GET` per chunk (about 181 MB in total; `Range` is used to resume). The requests carry a `VelaTrace-jlcpcb` User-Agent and nothing about your design. The file is checked (exact sizes, zip CRC-32, SQLite integrity check, expected columns, completeness) and stored in `jlc-catalog/` in the config folder with its SHA-256; searching it is offline.
- **Refresh JLCPCB stock/prices** contacts `cart.jlcpcb.com`: one `GET` per LCSC part number in the parts table, with that part number as the only parameter, at most one per second and 200 per click, 15 seconds and 300 kB each. No board, file name, reference, quantity, cookie or account is sent; JLCPCB sees your IP address and which part numbers you asked about. Answers are cached for 6 hours in `jlc-live/parts.json` (part number, stock, price breaks, time) and three failures in a row stop the run. This is the website's own undocumented endpoint, not an official API.

- **Run heavy checks** (footprint fit) asks first: "Look up N parts on easyeda.com (and DigiKey for M)?" with **Cached only** as the offline choice. It sends one `GET` per LCSC part number to `easyeda.com` (the component endpoint the LCSC/EasyEDA parts pages use; undocumented), at most one per second and 200 per run, 1 MB each; the parsed pads are cached in `part-fit/easyeda.json`. Only if you set up your own DigiKey developer app under Setup, parts that are not on LCSC are searched at `api.digikey.com` by part number or value (a token request, then one keyword search per part, at least 0.6 seconds apart, 50 per run) with your client ID and secret; the answer is kept in memory for that run only and never saved. Your answers about which part a footprint is are remembered per board in `part-fit/choices.json`. No board, file name or reference is sent.

All three use verified TLS to the fixed hosts above only, refuse redirects, and have size and time limits. Delete the `jlc-catalog`, `jlc-live` and `part-fit` folders to remove the data. **Write LCSC to board** and **Export JLCPCB files…** are local: the first makes the usual recovery copy in `.velatrace/backups`, the second runs `kicad-cli` on a temporary copy that is deleted afterwards.

## Update check (optional)

**Check for updates** sends one `GET` to `https://api.github.com/repos/F-Blaze/VelaTrace/releases` (prereleases included) with a `VelaTrace-update-check` User-Agent. No cookie, account, installation ID, board, file name or settings are sent; GitHub sees your IP address and that request. It uses verified TLS, refuses redirects, stops after 6 seconds and reads at most 2 MB. If you are offline it says it couldn't check and nothing else happens. A failed automatic check is not remembered, so it runs again the next time VelaTrace opens while you are online.

- **Manual check** (from the menu) always runs when you click it.
- **Automatic check** runs only after you answer yes to the one-time question, at most once a day; within the day the cached answer is reused without contacting GitHub. Answering no (or closing the question) keeps it off.
- Your answer and the last result (version, release link, notes, time) are stored in `updates.json` in the config folder. Delete it to be asked again.

## Update (only when you click)

Nothing is downloaded or installed in the background. When a newer release is offered, **Update** asks "Update to vX now? KiCad needs a restart." and only on **Yes**:

- It sends two `GET` requests with a `VelaTrace-update` User-Agent: one for the release's `SHA256SUMS` file and one for its `*-pcm.zip`, both at `https://github.com/F-Blaze/VelaTrace/releases/download/...`. GitHub answers those with a redirect to its file host (`release-assets.githubusercontent.com` or `objects.githubusercontent.com`), which is the only other host it follows. No cookie, account, installation ID, board, file name or settings are sent; GitHub sees your IP address and those requests. Verified TLS, at most 50 MB, 2 minutes in total.
- The zip is installed only if its SHA-256 matches the `SHA256SUMS` line for it. A release without that file is not installed this way: you get the manual steps instead.
- The download and the unpacked files go to `update/` in the config folder. Then the files in VelaTrace's plugin folder (KiCad's `3rdparty/plugins/com_github_f-blaze_velatrace`) are replaced and the VelaTrace entry in KiCad's `installed_packages.json` is set to the new version, as KiCad's **Plugin and Content Manager** would do. The previous files stay in `update/old` until the next update. Any error puts the previous files and entry back. At its next start KiCad installs any new Python packages the new version lists.
- Offline, it says so and changes nothing; the offer stays, so you can click **Update** again once you're back online.
- A git checkout, a copy not installed by the Plugin and Content Manager, or a version pinned there is never changed: you get the manual steps (Plugin and Content Manager, or the release zip with **Install from File**).
