# Live check

Everything here has passed on the testbed. This shows what is true on Kaggle itself. About ten minutes, and a few
minutes of quota; use a CPU session unless you want to see the GPU.

Do it in an empty folder. After each step, write the result in [evidence.md](../research/evidence.md).

| #   | Do                                                                                  | Good if                                                  |
| --- | ----------------------------------------------------------------------------------- | -------------------------------------------------------- |
| 1   | `kaglet login`                                                                      | The window closes by itself and says "Signed in"         |
| 2   | `kaglet init`, then `kaglet up`                                                     | Ends with "Connected: Python …"                          |
| 3   | `kaglet doctor`                                                                     | **"works while busy" is ok** (see below)                 |
| 4   | `kaglet exec "import time; time.sleep(60)"`; in a second terminal `kaglet stats` and `kaglet shell` | Both answer at once, while the cell runs |
| 5   | Make `hello.py`, then `kaglet run hello.py`                                         | Its output appears                                       |
| 6   | `kaglet sh -d 'for i in $(seq 60); do echo $i; sleep 1; done'`; switch Wi-Fi off and on; `kaglet job logs -f` | All 60 numbers are there |
| 7   | Close every browser window, wait 5 minutes, `kaglet status`                         | The session is still there                               |
| 8   | `kaglet jupyter`, and choose that address in VS Code                                | A cell runs                                              |
| 9   | `kaglet ssh` (internet must be on in the notebook)                                  | You get a prompt                                         |
| 10  | `kaglet input add titanic` (accept the competition's rules first)                   | It prints a folder that exists                           |
| 11  | `kaglet down` (needs an API token)                                                  | The session is gone from the website                     |

The single quotes in step 6 matter, in every terminal: in double quotes your own terminal fills in `$i` first.

**If step 2 fails:** start the session yourself and use `kaglet connect`. Then only the browser part needs work:
Kaggle has probably renamed a button.

**If step 3 says NO:** Kaggle's proxy drops our control messages. kaglet falls back to ordinary cells: `sync`, `run`,
`sh`, `get` and `put` still work, but wait for running cells, and `shell`, `forward` and `ssh` are not available.

**When reporting a problem,** `kaglet -v …` output is safe to share: addresses and tokens are removed. Look it over
all the same.
