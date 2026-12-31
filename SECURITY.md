# Security

deskhand runs on your machine with your permissions. This file says exactly what it can reach, what it refuses, and what it does with what it reads.

## What it can reach

Only the folders listed in `allowed_roots` in `~/.deskhand/config.json`. That list starts empty. `deskhand setup <folder>` or `deskhand config allow <folder>` adds one entry.

Every path, from every command, passes through `safety.guard()` before anything is read or written. The guard:

1. expands `~` and resolves symlinks, so a shortcut inside an allowed folder cannot point outside it;
2. refuses filesystem roots and a fixed list of system directories (`/etc`, `/usr`, `/bin`, `/sbin`, `/lib`, `/boot`, `/dev`, `/proc`, `/sys`, `/root`, `/var/lib`, and on Windows `%SystemRoot%`, `Program Files`, `ProgramData`);
3. refuses anything that is not inside an allowed folder, with a message telling you how to allow it if you meant to.

There is no `--force` and no override flag. If you want a path, you add the folder, deliberately.

## What it writes

- Inside the allowed folders: file moves, renames, and the subfolders `organize` creates.
- In `~/.deskhand/`: `config.json`, `profile.json`, `operations.log`, `applications/`, and `browser-profile/`.

It does not write anywhere else.

## Confirmation and dry runs

Every command that changes files prints the exact plan and then asks `[y/N]`. Two things override that, on purpose:

- `--dry-run` prints the plan and writes nothing.
- `--yes` skips the question. Without a terminal attached and without `--yes`, the tool refuses rather than guessing.

## The log

`~/.deskhand/operations.log` gets one JSON line per file operation:

```json
{"at": "2027-01-01T03:20:57+00:00", "action": "organize", "source": "/home/you/Documents/a.pdf", "destination": "/home/you/Documents/pdf/a.pdf", "result": "done"}
```

Read it with `deskhand log`. Nothing is pruned. Delete the file if you want a fresh start.

## Network

Two outbound connections exist, both triggered by a command you typed:

1. **The model endpoint** in your config (`https://api.openai.com/v1` by default). It receives the job posting text, the form field labels, your profile summary, and the drafted note. Nothing else. If you point `DESKHAND_BASE_URL` at a local Ollama, no model traffic leaves the machine.
2. **The job posting URL**, fetched over HTTPS when you run `jobs prepare` or opened in the browser when you run `jobs apply`.

There is no telemetry, no crash reporting, no update check, no analytics, and no upload of your files. `deskhand` contains no code that sends a file anywhere.

## Keys and secrets

The API key is read from `DESKHAND_API_KEY` at run time. It is never written to `config.json`, never logged, and redacted from error text. `.gitignore` excludes `.env`, `profile.json` and the whole `.deskhand/` directory, so a key or a CV cannot be committed by accident.

## The browser

`jobs apply` drives Chromium through Playwright. It uses a persistent profile at `~/.deskhand/browser-profile`, which is how a browser normally keeps cookies and logins. That means:

- cookies from a site you signed into stay in that folder, like any browser profile;
- deskhand never asks for, reads, or stores a password, and has no credential store in this version;
- the profile is a real credential surface: treat `~/.deskhand/browser-profile` like your browser's own profile folder.

The browser never clicks a submit button. It fills fields it can identify, uploads your CV if the form has a file input and you passed `--cv`, screenshots before and after, then hands control back to you.

## Known limits

- Form field detection is heuristic. A badly labelled field is left blank rather than guessed, and the run says which ones it skipped.
- Pages rendered entirely by JavaScript, or forms inside cross-origin iframes, may not be filled. The screenshots show what it actually saw.
- The allowlist guards the paths deskhand itself uses. It is not an operating system sandbox: a bug in this code runs with your user's permissions. That is what Docker is for, and the README says so.
- No signature checking on fetched pages, and no protection against a malicious posting: a posting is untrusted text, and it is only ever used as text to read and summarise.

## Reporting a problem

Open an issue at https://github.com/funnnkey/deskhand/issues with the command you ran and the output. Remove any personal paths first.
