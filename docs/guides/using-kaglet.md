# Using kaglet

Your folder stays on your PC. Kaggle's machine runs it. This page shows how to work that way, from the first minute to
the unusual cases.

- [Set up once](#set-up-once)
- [Your first project](#your-first-project)
- [One folder, one session](#one-folder-one-session)
- [What survives, and what does not](#what-survives-and-what-does-not)
- [Everyday work](#everyday-work)
- [Notebooks and VS Code](#notebooks-and-vs-code)
- [Data and files](#data-and-files)
- [The settings file](#the-settings-file)
- [Every command](#every-command)
- [When something goes wrong](#when-something-goes-wrong)
- [Scripts and automation](#scripts-and-automation)

## Set up once

You need Windows, macOS or Linux, Chrome or Edge, and [uv](https://docs.astral.sh/uv/) (or pipx).

```console
$ uv tool install D:\Projects\Apps\kaglet     # the folder with kaglet's code
$ kaglet login                                # sign in to Kaggle in the window that opens
```

To update later: close running kaglet commands, then the same line with `--reinstall`.

Your Kaggle account must be phone-verified before notebooks may use the internet or a GPU; that is Kaggle's rule.

**Optional: an API token.** Only `quota`, `save`, `logs`, `output` and `down` need it. Create one in your
[Kaggle settings](https://www.kaggle.com/settings), or run `kaggle auth login` if you have the official tool.

## Your first project

```console
$ cd my-project
$ kaglet init              # writes kaglet.toml
$ kaglet run train.py      # opens a session, sends your files, runs it, shows the output
```

The first command takes about a minute, because Kaggle has to start a machine. After that, commands take a second or
two. A browser window opens for a moment and closes by itself. If Kaggle asks you something there, answer it.

In your code, write results to a folder called `outputs`. They appear in `outputs` on your PC by themselves.

## One folder, one session

Each project folder has its own Kaggle notebook, and so its own session. You do not have to manage it:

| You are in a folder where…                 | …and you type `kaglet run train.py`                                |
| ------------------------------------------ | ------------------------------------------------------------------ |
| there was never a session                  | A notebook and a session are created                               |
| a session is running                       | It is used, with everything still in place                         |
| the session has ended                      | A new one opens for the same notebook, and is made ready again     |
| there is no `kaglet.toml`                  | Nothing opens. Use `kaglet init` or `kaglet up` first              |

- Subfolders belong to the project above them.
- Two folders can have sessions at the same time, as far as Kaggle allows (it is strict with GPUs).
- `kaglet status` shows this folder's session, `kaglet sessions` shows all of them.
- To use a notebook you already have: `kaglet up owner/notebook-name`, or its link. `kaglet up --new` makes a new one.
- To stop it: `kaglet down`, or the power button on the website. **A forgotten session uses up your weekly hours.**

`ls`, `get`, `pull`, `job`, `vars`, `stats` and `status` never open a session, because a new machine would have nothing
to show.

## What survives, and what does not

| What happened                                 | Variables | Running job | Files on Kaggle | Files on your PC |
| --------------------------------------------- | --------- | ----------- | --------------- | ---------------- |
| You closed the terminal or VS Code            | stay      | goes on     | stay            | stay             |
| The internet went away for a few minutes      | stay      | goes on     | stay            | stay             |
| `kaglet restart`                              | **gone**  | goes on     | stay            | stay             |
| The kernel ran out of memory                  | **gone**  | goes on     | stay            | stay             |
| Nobody was connected for a long time, or 12 hours are over: Kaggle ends the session | **gone** | **gone** | **gone** | stay |

**Kaggle ends a session when nobody is connected to it,** even if code is running. We measured it: after 55 minutes
alone, a session with a running job was gone, and so was one with a running cell. Those with an open connection lived.
kaglet handles this for you:

- `kaglet run -d` and `kaglet sh -d` leave a small process on your PC that stays with the job, saves its log to
  `outputs/jobs/` and brings the results home. It ends when the job ends. `kaglet status` warns about a job that has no
  such company; `kaglet job watch` gives it some.
- **So for a long job your PC must stay on, awake and online.** Short breaks do not matter. Being away for more than
  about half an hour can cost you the session. To train with your PC off, use Kaggle's own batch run:
  `kaglet save notebook.ipynb --run`.
- **For long work use `run -d`,** not a plain `run` in a terminal that you may close: closing it leaves the job alone.
- `kaglet dev` lets go of the session after 45 minutes without a save, so that a forgotten terminal does not use up
  your hours. It connects again when you save. An open `shell`, `ssh` or VS Code notebook does keep the session going;
  close it when you leave.
- About 12 hours after its start, Kaggle ends any session.

**So that a lost session costs little:**

1. Write results and checkpoints to `outputs`. While a job or notebook is being followed, they are copied to your PC every minute.
2. In long training, save a checkpoint now and then, and start from the last one if there is one:
   `kaglet put outputs/last.pt outputs/` sends it back to a new session.
3. Put datasets under `inputs` and installs under `setup` in `kaglet.toml`. Every new session gets them.

## Everyday work

**Keep a folder in step while you edit.** Leave this running in a terminal; every save is on Kaggle a moment later.

```console
$ kaglet dev
```

**Run things.**

```console
$ kaglet run train.py --epochs 3      # sync first, then run; Ctrl+C stops it
$ kaglet run -d train.py              # leave it running; for anything long
$ kaglet job ls                       # what is running and what has finished
$ kaglet job logs -f                  # watch the latest one again; Ctrl+C only stops watching
$ kaglet job stop
$ kaglet sh nvidia-smi                # any shell command
$ kaglet sh 'for i in $(seq 3); do echo $i; done'
```

Use **single quotes** when a command contains `$`. In double quotes your own terminal fills it in before Kaggle sees it.

**Work in the live kernel,** where variables stay between commands.

```console
$ kaglet exec "import pandas as pd; df = pd.read_csv('/kaggle/input/competitions/titanic/train.csv')"
$ kaglet exec "df.head()"
$ kaglet repl                         # line by line
$ kaglet vars                         # what is in memory
$ kaglet interrupt                    # stop a cell; variables stay
$ kaglet restart                      # start fresh
```

After changing a module that the kernel has already imported: `kaglet sync --reload`, then import it again.

**A terminal on the machine:** `kaglet shell`. It works while a cell is running. `exit` leaves it.

**See the machine:** `kaglet stats --watch` shows processor, memory, disk and GPU.

## Notebooks and VS Code

There are three ways. Pick the first that fits.

**1. Notebooks in VS Code, running on Kaggle**

```console
$ kaglet jupyter        # keep this terminal open
```

Copy the address it prints. In VS Code open the notebook, choose **Select Kernel → Existing Jupyter Server**, and paste
it. The address is new each time you start `kaglet jupyter`. If the session ends meanwhile, run `kaglet up` in another
terminal, then choose the kernel again.

**2. Run a notebook from the terminal**

```console
$ kaglet notebook analysis.ipynb                   # saves analysis.executed.ipynb
$ kaglet notebook analysis.ipynb --cells 2-5
```

**3. All of VS Code on Kaggle's machine**

```console
$ kaglet ssh --install
```

Then in VS Code: **Remote-SSH: Connect to Host → kaggle-<your folder>**. Run it again after each new session. Files you
edit this way are on Kaggle only, so copy them home. It needs internet switched on in the notebook.

**Open a web page that runs on Kaggle,** such as TensorBoard or Gradio:

```console
$ kaglet run -d app.py
$ kaglet forward 7860       # then open http://127.0.0.1:7860
```

## Data and files

| Direction                    | How                                                                                      |
| ---------------------------- | ---------------------------------------------------------------------------------------- |
| Your code → Kaggle           | By itself with `run`, `notebook` and `dev`; or `kaglet sync`                              |
| Results → your PC            | By itself into `outputs`; `kaglet pull` also brings files over 50 MB                      |
| Any other file → your PC     | `kaglet get "logs/**/*.csv"`, `kaglet get models -o here`                                 |
| A big file → Kaggle          | `kaglet put weights.pt models/`                                                          |
| Kaggle data → the session    | `kaglet input add uciml/iris --save`; then it is under `/kaggle/input`                    |

- On Kaggle your project is in `/kaggle/working/<folder name>`. Paths you give start there, so `kaglet cat log.txt` is
  your project's `log.txt`. For anything else write the full path, such as `/kaggle/input`.
- **Speed:** on the connection we tested, about 0.5 MB per second each way. For gigabytes, make a Kaggle dataset.
- For competition data, accept the rules on the website first.
- **Never sent:** `.env`, keys, tokens, `.git`, virtual environments, `outputs`, and whatever `.gitignore` or
  `.kagletignore` names. Files over 50 MB are skipped, with a message.
- **Nothing is overwritten silently.** If a file was changed on Kaggle, `sync` stops and names it. If you changed a
  result on your PC, `pull` keeps yours. `--force` overrides both.

## The settings file

`kaglet init` writes `kaglet.toml`. Everything in it is optional.

```toml
notebook = "you/your-notebook"               # filled in by the first session
remote_dir = "/kaggle/working/my-project"
auto_up = true                               # false: only `kaglet up` opens sessions

[sync]
ignore = ["data/raw/"]                       # besides .gitignore
max_file_mb = 50
max_total_mb = 200

[run]
results = ["outputs"]                        # folders that come back to your PC

[session]                                    # done on every new session
inputs = ["uciml/iris", "titanic"]
setup = "pip install -q -r requirements.txt"

[run.env]                                    # for run, sh and setup
WANDB_MODE = "offline"
```

- **Do not put secrets in this file** if you share the project. On Kaggle, use Add-ons → Secrets.
- `accelerator` and `internet` count only when kaglet creates the notebook with an API token. Otherwise choose the GPU
  and internet on the website, in the notebook's settings. Kaggle remembers them. Changing them restarts the session.
- **A folder in `results` only comes back;** it is never sent. Do not list a folder that holds code or input.

## Every command

`kaglet COMMAND --help` shows all options.

| Command                                             | What it does                                                    |
| --------------------------------------------------- | --------------------------------------------------------------- |
| `init` · `login`                                    | Make a project · sign in once                                   |
| `up` · `up NOTEBOOK` · `up --new`                   | Resume or open the session · for a certain notebook · a new one |
| `connect` · `disconnect`                            | Use a pasted address · forget it (the session goes on)          |
| `status` · `sessions` · `doctor`                    | This folder · all folders · find what is wrong                  |
| `down`                                              | Stop the session (needs a token)                                |
| `sync` · `dev`                                      | Send changes once · at every save                               |
| `run` · `sh` · `job ls/logs/watch/stop/rm`          | Programs, and what became of them                               |
| `exec` · `repl` · `notebook` · `vars`               | The live kernel                                                 |
| `interrupt` · `restart`                             | Stop a cell · empty the kernel                                  |
| `shell` · `ssh` · `jupyter` · `forward`             | Terminal, VS Code, ports                                        |
| `ls` · `cat` · `get` · `put` · `pull` · `rm`        | Files on Kaggle                                                 |
| `stats` · `input add/ls`                            | The machine · its data                                          |
| `quota` · `save` · `logs` · `output`                | Hours left · save a version, its log and files (need a token)   |

Options before the command: `-C FOLDER`, `--json`, `--no-up`, `--wait SECONDS`, `-v`.

## When something goes wrong

Start with `kaglet doctor`. It checks every part and says what to do.

| You see                                                | Do                                                                                   |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------ |
| *This folder is not connected to a Kaggle session*     | `kaglet up`                                                                          |
| *The Kaggle session has ended*                         | The same. Files that were only on Kaggle are gone; look in `outputs` on your PC       |
| The window opens, but no session starts                | Look at the window: Kaggle may want a sign-in or a click on **Run → Start Session**. Your GPU hours may be used up, or another session may be in the way |
| *The kaglet browser window could not start*            | Close a kaglet window left from before                                               |
| *No connection to Kaggle; trying again…*               | Nothing. It goes on when the internet is back. Jobs were not affected                |
| *The kernel is running a cell, and kaglet has not been loaded* | Wait for the cell, or `kaglet interrupt`. It happens only at the first contact  |
| *Changed on the runtime, not by kaglet*                | `kaglet cat FILE` to look, `kaglet get FILE` to keep it, `kaglet sync --force` to replace it |
| `ModuleNotFoundError` after a new session              | Add the install to `setup` in `kaglet.toml`                                          |
| *No Kaggle API token was found*                        | Only needed for the five commands named above                                         |
| Updating kaglet fails: a file is in use                | A job is still being watched. Wait for it, or stop it with `kaglet job stop`         |
| VS Code: the kernel does not answer                    | `kaglet jupyter` must be running; paste its newest address                           |
| Out of memory, `kernel died`                           | `kaglet stats`, then smaller batches. Jobs were not affected                          |

**No browser on this machine?** Start the session on the website, choose **Run → Kaggle Jupyter Server**, copy the
**VS Code Compatible URL**, run `kaglet connect` and paste it. Treat that address like a password.

## Scripts and automation

`--json` prints one JSON object; `ok` says whether it worked. `run` and `sh` end with the program's own exit code.
Otherwise: 1 failed, 2 wrong use, 3 no session, 4 no token, 5 not found, 6 conflict or busy, 7 Kaggle or the network
failed, 130 Ctrl+C.

```console
$ kaglet --json --no-up status
```

`--no-up` makes a command fail with 3, instead of opening a browser window.
