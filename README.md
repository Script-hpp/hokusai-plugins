# Hokusai plugins

Extras for [Hokusai Bench](https://github.com/Script-hpp/hokusai-bench) that only some people need. Hokusai ships none of them. You add one yourself, and you can remove it again at any time.

Plugins need a version of Hokusai with a "Plugins" page in the sidebar. It is not released yet.

| Plugin | What it does |
|---|---|
| `remote-model` | Volta works on your laptop, the model runs on a stronger PC of yours |

## Use one

Open "Plugins" in the sidebar. Or in a terminal:

```bash
bench plugins find
bench plugins add remote-model
bench plugins on remote-model
bench plugins remove remote-model
```

## `remote-model`

**With a code.** Add the plugin on both PCs. On the strong one choose a model and click "Share" (`bench plugins share remote-model`). Enter the code on the other one. No account, no VPN, no SSH.

The connection is made by [dumbpipe](https://github.com/n0-computer/dumbpipe), an open program that the plugin loads from GitHub and checks against a fixed checksum. It is encrypted from end to end. It goes directly from PC to PC, or over a relay server of its makers when a network blocks that. Whoever has the code can use the model, and nothing else on that PC. "New code" makes the old one useless.

**Over SSH.** SSH has to work without a password, and your laptop must know the PC already. Enter `you@your-pc`. The model starts there with your next order, and leaves the memory when the connection ends.

In both cases your files and commands stay on the laptop. Your messages and the files that Volta reads go to the other PC, which needs Hokusai too.

## Safety

A plugin is Python code with the same rights as Hokusai. There is no sandbox around it. Hokusai reads only this list, and it checks the SHA-256 checksum of every file against `index.json`. That protects against damaged or mixed up files, not against someone who takes over this repository. New versions are loaded only when you click.

## Change a plugin

1. Change it and raise `version` in its `plugin.toml`.
2. Run `python tools/index.py`, commit, and set the tag that it prints.
3. Tests: `python -m pytest tests`, with Hokusai Bench installed in the same Python.

A plugin is a folder with a `plugin.toml` (name, texts, form fields) and a `plugin.py`. The functions it needs are described in `src/atelier/plugins.py` of Hokusai Bench.
