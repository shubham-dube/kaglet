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

You need Python 3.11 or newer, Chrome or Edge, and [uv](https://docs.astral.sh/uv/) or pipx.

```console
$ uv tool install .            # in the folder with this code
$ kaglet login                 # once: sign in to Kaggle in the window that opens
$ kaglet doctor                # checks everything
```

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
$ bash testbed/build.sh        # once: a copy of Kaggle's runtime in Docker
$ bash tests/run.sh            # everything, about a minute
```

Not affiliated with Kaggle. MIT licence.
