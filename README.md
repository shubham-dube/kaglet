# kaglet

**Use Kaggle's machines, GPU included, from your own folder, editor and terminal.** Your files stay on your PC. You type
a command, and it runs on Kaggle.

```console
$ cd my-project
$ kaglet init
$ kaglet run train.py          # opens this folder's session, sends your code, runs it, brings the results back
```

There is no upload step and no copying into browser cells. Every folder has its own Kaggle session: kaglet opens it when
you need it, goes on with it if it is still running, and sets up a new one when Kaggle has ended the old.

## Install

You need [Git](https://git-scm.com/downloads), and Chrome or Edge. Python is installed for you if it is missing.

**1. Install uv,** the tool that installs kaglet. Skip this if you have it. Then open a new terminal.

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```bash
# macOS and Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**2. Install kaglet, and sign in once.**

```console
$ uv tool install git+https://github.com/shubham-dube/kaglet
$ kaglet login                 # sign in to Kaggle in the window that opens
```

**3. Try it.**

```console
$ mkdir kaglet-hello
$ cd kaglet-hello
$ kaglet init
$ kaglet sh nproc              # the first time takes about a minute; prints how many processors Kaggle gave you
```

If `kaglet` is not found, run `uv tool update-shell` and open a new terminal. `kaglet doctor` finds other problems.

**Update:** `uv tool upgrade kaglet`. **Remove:** `uv tool uninstall kaglet`.

An API token is optional. Only `quota`, `save`, `logs`, `output` and `down` need one.

## What you can do

| You want to                          | Type                                                            |
| ------------------------------------ | --------------------------------------------------------------- |
| Run a script, and leave it running   | `kaglet run train.py` · `kaglet run -d train.py`                |
| Send every save at once              | `kaglet dev`                                                    |
| Run a shell command                  | `kaglet sh nvidia-smi`                                          |
| Get a real terminal there            | `kaglet shell`                                                  |
| Use the live kernel                  | `kaglet exec "df.head()"` · `kaglet repl`                       |
| Run notebooks from VS Code           | `kaglet jupyter`, then Select Kernel → Existing Jupyter Server  |
| Use all of VS Code there             | `kaglet ssh --install`, then Remote-SSH                         |
| Get files                            | `outputs/` comes back by itself · `kaglet get` · `kaglet pull`  |
| Add a dataset, now and in future     | `kaglet input add uciml/iris --save`                            |
| Open TensorBoard or Gradio           | `kaglet forward 6006`                                           |
| See what is going on                 | `kaglet status` · `kaglet sessions` · `kaglet stats`            |

Everything except running cells also works **while a cell is running**.

**→ [The guide](docs/guides/using-kaglet.md)** explains all of it: sessions and folders, what survives when Kaggle ends
a session, VS Code, data, settings, every command, and what to do when something goes wrong.

## Good to know

- **Kaggle ends sessions** that nobody is connected to, and all of them after about 12 hours. Files that are only there
  are then gone. Write results to `outputs/`, and they come home while your code runs. For long jobs use `run -d` and
  leave your PC on: kaglet stays with the job until it is done.
- **Nothing is overwritten silently,** here or there. Secrets such as `.env` and keys are never sent.
- **A lost connection does not hurt a running job.** kaglet goes on where it was.
- **Choose the GPU and internet on the website,** in the notebook's settings. Kaggle remembers them.
- kaglet uses your own account and quota, and does not get around Kaggle's limits. Read Kaggle's terms for yourself.

## Status

Alpha. The daily work is proven on live Kaggle sessions (December 2026) on Windows. See
[what is proven, and what is not](docs/research/evidence.md).

## For developers

[docs/](docs/README.md) has the architecture, the decisions and the evidence; [AGENTS.md](AGENTS.md) the working rules.

```console
$ git clone https://github.com/shubham-dube/kaglet
$ cd kaglet
$ bash testbed/build.sh        # once: a copy of Kaggle's runtime in Docker
$ bash tests/run.sh            # everything, about a minute
```

Not affiliated with Kaggle. MIT licence.
