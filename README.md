# deskhand

A small agent that runs on your own machine. It tidies your files and it prepares job applications. You can type commands or just talk to it, and it can run entirely on a model on your own computer through Ollama. It never sends an application for you.

Three things it does:

- **Files.** List, search (by name, text, or date), find duplicates, summarise a folder, organise files into subfolders, rename in sequence, move.
- **Applications.** Open a job posting in a real browser, read it, draft a cover note from your profile, fill the form it can see, screenshot every step, and stop before the submit button.
- **Chat.** Say what you want in plain words and it does it with those same file operations, on a local model, with no key and nothing leaving the machine. See [chat mode](#chat-mode-say-what-you-want).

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

Those two lines download Chromium and install the system libraries it needs. They take a couple of minutes.

**3. First run, one command.** This creates the config and allows exactly one folder:

```bash
python3 -m deskhand setup ~/Documents
```

It prints what it found: the config path, the folder it may touch, and whether a model key is set.

## The model key

File commands need no key at all, and neither does chat mode, which runs on a model on your own machine by default. A key is only for the parts that draft words with a hosted model: a cover note in `jobs prepare` or `jobs apply` (the rule-based filling works without one).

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

Or keep everything on the machine with [Ollama](https://ollama.com): `export DESKHAND_BASE_URL="http://localhost:11434/v1"` and `export DESKHAND_MODEL="qwen3:4b"`. Then no text leaves your computer at all. Chat mode does this for you without any of these variables.

The key lives in your shell, not in a file. deskhand never writes it to disk, never logs it, and redacts it from error messages.

## Chat mode: say what you want

`python3 -m deskhand chat` opens a conversation. You say what you want in plain words and the agent does it with the file operations that already exist. It runs on a model on your own machine through [Ollama](https://ollama.com), so there is no key to buy and nothing leaves your computer.

**1. Install Ollama**, once, in the same Ubuntu terminal:

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

**2. Pull a model**, once, about 2.5 GB:

```bash
ollama pull qwen3:4b
```

**3. Talk to it:**

```bash
python3 -m deskhand chat
```

```
deskhand chat
  model    qwen3:4b at http://localhost:11434/v1
  folders  /home/you/Documents
  nothing leaves this machine
  /quit to leave, /help for examples

you > what is in my Documents folder
  [files_summary] {"path": "/home/you/Documents"}
  /home/you/Documents: 214 files in 12 folders, 3.1 GB
  types: pdf 96, jpg 61, docx 22, txt 18
deskhand > Your Documents folder holds 214 files in 12 folders, 3.1 GB in total. Mostly PDFs.

you > tidy the loose ones by type
  [files_organize] {"path": "/home/you/Documents", "by": "type"}
  /home/you/Documents/notes.txt -> /home/you/Documents/txt/notes.txt
  /home/you/Documents/scan.pdf -> /home/you/Documents/pdf/scan.pdf
Move 2 files in /home/you/Documents into subfolders by type? [y/N]
> y
  2 done, 0 skipped or failed (logged to /home/you/.deskhand/operations.log)
deskhand > Filed both loose files: scan.pdf into pdf, notes.txt into txt.
```

In there it can summarise a folder, search, find duplicates, organise, rename, move, and prepare an application from a posting link. Those are the same seven operations the commands use. Nothing new is given to the model.

The limits are the same as everywhere else:

- **Reading is free.** Asking what is in a folder runs straight away.
- **Every change asks first.** The plan is printed line by line and nothing moves until you type `y`, exactly like the command line. `deskhand --dry-run chat` shows plans and writes nothing; `deskhand --yes chat` skips the question, which is for scripts only.
- **Outside the allowlist is a refusal, not a question.** If you ask it about `/etc` or a folder you never allowed, it says so and stops.
- **It never submits an application and never asks for a password.** There is no tool for either, so it cannot do them even if you tell it to.
- **It remembers the conversation**, so "now do the same in the other folder" works. `/quit` leaves, `/help` lists examples.

If Ollama is not running it says so, with the command that starts it, instead of a stack trace. If the model is not pulled yet, it names the `ollama pull` line to run.

### Which model to pull

qwen3 is the family Ollama's own tool-calling examples use, and the 4B one is the size that fits a laptop:

| Model | Download | Comfortable on | Notes |
| --- | --- | --- | --- |
| `qwen3:4b` | 2.5 GB | 8 GB RAM | the default; enough for files and short answers |
| `qwen3:8b` | 5.2 GB | 16 GB RAM | steadier when a request is vague |
| `qwen3:14b` | 9.3 GB | 24 GB RAM or a GPU | only on a quick machine |

qwen3 thinks for a few seconds before each answer, so the first reply of a turn takes a moment. Any other model Ollama can run with tool support works too: `python3 -m deskhand chat --model <name>`, or set `DESKHAND_MODEL`. `deskhand doctor` prints which model and endpoint chat will use.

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

- **One allowlist.** `~/.deskhand/config.json` holds `allowed_roots`. A path outside those folders is refused, not prompted. Symlinks are resolved first, so a shortcut cannot walk out of the allowed folder. Chat mode goes through the same guard on every tool call the model makes.
- **System folders are refused outright.** `/etc`, `/usr`, `/bin`, `/proc`, `C:\Windows`, `Program Files` and a bare drive root are never touched.
- **Confirmation before writing.** Every move, rename or organise asks first. `--dry-run` prints the plan and changes nothing. `--yes` skips the question for scripts, and refuses to run silently when there is no terminal.
- **A log of every operation.** One JSON line per file operation in `~/.deskhand/operations.log`, with the source, the destination and the result.
- **A narrow network.** Two things go out: the model call you configured, and the job posting URL you asked it to read. Nothing else. No telemetry, no analytics, no file uploads anywhere.

Do not allow `/mnt/c` itself. Allow the folder you actually work in, such as `/mnt/c/Users/You/Documents`. Allowing the whole drive turns the allowlist into decoration.

More detail in [SECURITY.md](SECURITY.md).

## What leaves your machine

| What | When | Where it goes |
| --- | --- | --- |
| The conversation, and whatever a tool reads (a folder summary, a search result) | only in chat mode | nowhere, when the endpoint is the Ollama on your machine, which is the default. If you point `DESKHAND_BASE_URL` at a remote endpoint, they go there. |
| The text of a job posting, and the field labels on its form | only when you run `jobs apply` or `jobs prepare` with a key set | the model endpoint in your config |
| Your profile summary and the drafted note | only when drafting with a key set | the same endpoint |
| The job posting URL | when you ask it to read a posting, from a command or from chat | that site, over HTTPS |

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
  chat.py       the conversation: the tools, the plans, the confirmations
  safety.py     the path guard and the confirmation prompt
  fileops.py    list, search, dedupe, organise, rename, move
  journal.py    the append-only operation log
  jobs.py       read a posting, extract the facts, draft the note
  browser.py    Playwright: open, screenshot, fill, stop before submit
  llm.py        the only code that calls a model
  config.py     one JSON config file
tests/          86 tests, standard library unittest
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

They cover the path guard (including symlink escape and `..` traversal), the file operations, the dry-run path, the posting extractor, the form-field matcher, and chat mode: the tool-call parsing, the confirmation path, and an end-to-end run of the real chat loop against a stand-in model server that speaks the same OpenAI-compatible API Ollama does (`tests/fake_llm_server.py`, so no model is needed to test it). CI runs them on every push.

## License

MIT. See [LICENSE](LICENSE).
