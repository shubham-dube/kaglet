# kaglet

Work on a live Kaggle runtime from your own editor and terminal. Your files stay on your machine; Kaggle's GPU runs them.

```console
$ kaglet up                          # opens your Kaggle session and connects this folder to it
$ kaglet dev                         # every save is on the runtime a moment later
$ kaglet run train.py --epochs 3     # live output, the script's own exit code
$ kaglet shell                       # a real terminal, also while a cell is running
$ kaglet get "models/**/*.pt"        # bring the results home
```

> **Status: alpha.** The daily loop is proven on a live Kaggle session (December 2026).
> [What is proven, and what is not yet](docs/research/evidence.md).

## Install

Python 3.11 or newer, and Chrome or Edge. From a copy of this repository:

```console
$ uv tool install .          # or: pipx install .
$ kaglet login               # once: sign in to Kaggle in kaglet's own browser window
```

For `quota`, `save`, `logs`, `output` and `down`, kaglet uses the official Kaggle CLI's token
(`kaggle auth login`, or an API token from your Kaggle settings). Everything else works without one.

## Start

```console
$ cd my-project
$ kaglet init                # writes kaglet.toml
$ kaglet up                  # first time: creates or opens a notebook, then connects
$ kaglet doctor              # checks every part
```

Without a browser: start a session on the website, choose **Run → Kaggle Jupyter Server**, copy the
**VS Code Compatible URL**, run `kaglet connect` and paste it. That address is a password to your session.

## What it does

| You want to                             | Command                                                                |
| --------------------------------------- | ---------------------------------------------------------------------- |
| Send your code                          | `sync`, or `dev` to do it at every save                                |
| Run a script or a shell command         | `run train.py`, `sh nvidia-smi`; add `-d` to leave it running           |
| See and stop background work            | `job ls`, `job logs -f`, `job stop`                                    |
| Use the live kernel                     | `exec "df.head()"`, `repl`, `vars`, `interrupt`, `restart`             |
| Run a local notebook there              | `notebook analysis.ipynb`                                              |
| Move files of any size                  | `put`, `get`, `ls`, `cat`, `rm`                                        |
| Watch the machine                       | `stats`                                                                |
| Open TensorBoard, Gradio, an API…       | `forward 6006`                                                         |
| Use VS Code notebooks on the kernel     | `jupyter`, then Select Kernel → Existing Jupyter Server                |
| Use all of VS Code on the runtime       | `ssh --install`, then Remote-SSH → Connect to Host                     |
| Attach a dataset, model or competition  | `input add owner/name`                                                 |
| Save a version, see quota, stop         | `save`, `logs`, `output`, `quota`, `down`                              |

`kaglet COMMAND --help` explains each. Put `--json` before a command to get one JSON object, for scripts.

## Good to know

- **Your code goes one way,** from your folder to the runtime. If a file was changed there, sync stops and tells you
  instead of replacing it. Results come back with `get`, only when you ask.
- **`.gitignore` is respected,** and `.env`, keys and tokens are never sent. Add more in `.kagletignore`.
- **Use single quotes around `$`,** as in `kaglet sh 'echo $HOME'`: in double quotes your own terminal fills it in first.
- **A lost connection does not hurt your work.** `run` and `sh` are jobs on the runtime; `kaglet job logs -f` picks
  up where you were.
- **The session is still Kaggle's.** It ends by Kaggle's rules and quota, and unsaved files go with it. kaglet does
  not keep idle sessions alive.
- **Changing the GPU or internet setting** is done on the website; Kaggle offers no supported way for a live session.

## How it works, and how to help

[docs/](docs/README.md) has the design, the decisions, and what we know about Kaggle and how sure we are.
Working on kaglet itself: [AGENTS.md](AGENTS.md).

Not affiliated with Kaggle. MIT licence.
