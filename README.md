# deskhand

A small agent that runs on your own machine. It tidies your files and it prepares job applications. It talks to a model only when you give it a key, and it never sends an application for you.

Two things it does:

- **Files.** List, search (by name, text, or date), find duplicates, summarise a folder, organise files into subfolders, rename in sequence, move.
- **Applications.** Open a job posting in a real browser, read it, draft a cover note from your profile, fill the form it can see, screenshot every step, and stop before the submit button.

![deskhand filling a test application form](docs/screenshot-filled-form.png)

*The browser run against a local test form: name, email, phone, city, LinkedIn and the cover note filled, CV attached, submit left alone.*

## What it deliberately cannot do

- It cannot submit an application. There is no code path that clicks submit, and the last step is always yours.
- It cannot touch a folder you did not name. Every path goes through one guard, and outside the allowlist it refuses rather than asks.
- It cannot store a password. There is no credential store in this version. It uses a local browser profile for cookies, the same way Chrome does, and it never reads or saves what you type into a login box.
- It cannot fill a form behind a login it has not been given. If the posting needs an account, you sign in once in the browser window and the profile keeps it.

A password vault, and a submit step behind an explicit confirmation, are the obvious next versions. They are not in this one.

## Setup on Windows, through WSL2

The agent runs in Linux. On Windows that means WSL2, and your Windows folders show up under `/mnt/c`.

**1. Install WSL2.** Open PowerShell as administrator and run one command:

```powershell
wsl --install -d Ubuntu
```

Restart when it asks, then open "Ubuntu" from the Start menu and make a username and password. You are now in a Linux terminal.

**2. Install the tools.** In that Ubuntu terminal:

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip git
git clone https://github.com/funnnkey/deskhand.git
cd deskhand
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-browser.txt
python3 -m playwright install chromium
sudo "$(which python3)" -m playwright install-deps chromium
```

That last line downloads Chromium and installs the system libraries it needs. It takes a couple of minutes.

**3. First run, one command.** This creates the config and allows exactly one folder:

```bash
python3 -m deskhand setup ~/Documents
```

It prints what it found: the config path, the folder it may touch, and whether a model key is set.

## The model key

File commands need no key at all. Drafting a cover note with a model does, and so does the model-assisted form filling (the rule-based filling works without one).

Get a key from [OpenAI](https://platform.openai.com/api-keys), then in the same Ubuntu terminal:

```bash
export DESKHAND_API_KEY="sk-..."
```

To keep it between sessions, add that line to `~/.bashrc`.

Any OpenAI-compatible endpoint works, so you can point it somewhere else:

```bash
export DESKHAND_BASE_URL="https://api.groq.com/openai/v1"
export DESKHAND_MODEL="llama-3.3-70b-versatile"
```

Or keep everything on the machine with [Ollama](https://ollama.com): `export DESKHAND_BASE_URL="http://localhost:11434/v1"` and `export DESKHAND_MODEL="llama3.1"`. Then no text leaves your computer at all.

The key lives in your shell, not in a file. deskhand never writes it to disk, never logs it, and redacts it from error messages.

## Everyday commands

```bash
# what is in a folder
python3 -m deskhand files summary ~/Documents

# find something
python3 -m deskhand files search ~/Documents --text "invoice"
python3 -m deskhand files search ~/Documents --name "*.pdf" --newer-than 2026-01-01

# what is duplicated
python3 -m deskhand files dups ~/Documents

# see the plan first, always
python3 -m deskhand --dry-run files organize ~/Documents --by type

# then do it (asks y/N)
python3 -m deskhand files organize ~/Documents --by type

# rename in a folder
python3 -m deskhand files rename ~/Documents/scans --pattern "{n}-{stem}"

# what has been touched
python3 -m deskhand log
```

For an application:

```bash
python3 -m deskhand jobs apply "https://example.org/jobs/research-associate" --cv ~/Documents/cv.pdf
```

A browser window opens, you watch it read the page and fill the fields, and it stops at the submit button with the form filled. Screenshots and the drafted cover note are saved under `~/.deskhand/applications/`.

Without a browser, or to just draft the words:

```bash
python3 -m deskhand jobs prepare "https://example.org/jobs/research-associate"
python3 -m deskhand jobs prepare "https://example.org/job" --posting-text examples/sample-posting.txt
```

Your details live in `~/.deskhand/profile.json`. Start from the template:

```bash
python3 -m deskhand jobs profile --init
cp examples/profile.example.json ~/.deskhand/profile.json   # then edit it
```

Global flags (`--dry-run`, `--yes`, `--json`, `--config`) go before the group name: `deskhand --dry-run files organize ...`.

## How it stays contained

- **One allowlist.** `~/.deskhand/config.json` holds `allowed_roots`. A path outside those folders is refused, not prompted. Symlinks are resolved first, so a shortcut cannot walk out of the allowed folder.
- **System folders are refused outright.** `/etc`, `/usr`, `/bin`, `/proc`, `C:\Windows`, `Program Files` and a bare drive root are never touched.
- **Confirmation before writing.** Every move, rename or organise asks first. `--dry-run` prints the plan and changes nothing. `--yes` skips the question for scripts, and refuses to run silently when there is no terminal.
- **A log of every operation.** One JSON line per file operation in `~/.deskhand/operations.log`, with the source, the destination and the result.
- **A narrow network.** Two things go out: the model call you configured, and the job posting URL you asked it to read. Nothing else. No telemetry, no analytics, no file uploads anywhere.

Do not allow `/mnt/c` itself. Allow the folder you actually work in, such as `/mnt/c/Users/You/Documents`. Allowing the whole drive turns the allowlist into decoration.

More detail in [SECURITY.md](SECURITY.md).

## What leaves your machine

| What | When | Where it goes |
| --- | --- | --- |
| The text of a job posting, and the field labels on its form | only when you run `jobs apply` or `jobs prepare` with a key set | the model endpoint in your config |
| Your profile summary and the drafted note | only when drafting with a key set | the same endpoint |
| The job posting URL | when you ask it to read a posting | that site, over HTTPS |

Nothing else. Files are read locally and never uploaded. The operation log and your profile stay in `~/.deskhand/`.

## Notes for WSL2

- On Windows 11, WSLg shows the browser window normally. On Windows 10 there is no display server, so add `--headless` and read the screenshots instead.
- Keep the project inside the Linux filesystem (`~/deskhand`), not under `/mnt/c`. It is much faster, and the virtualenv behaves.
- Files under `/mnt/c` are Windows files. Moving them is slower than moving files inside Linux, and Windows permissions apply.

## A tighter option, later

Docker gives you a real boundary: the agent sees only the folder you mount into the container, and nothing else on the machine exists for it. That is the right next step if you plan to let it run unattended. It is not set up here because it doubles the setup steps, and this version is meant to be watched.

## Project layout

```
deskhand/
  cli.py        the command line
  safety.py     the path guard and the confirmation prompt
  fileops.py    list, search, dedupe, organise, rename, move
  journal.py    the append-only operation log
  jobs.py       read a posting, extract the facts, draft the note
  browser.py    Playwright: open, screenshot, fill, stop before submit
  llm.py        the only code that calls a model
  config.py     one JSON config file
tests/          35 tests, standard library unittest
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

They cover the path guard (including symlink escape and `..` traversal), the file operations, the dry-run path, the posting extractor, and the form-field matcher. CI runs them on every push.

## License

MIT. See [LICENSE](LICENSE).
