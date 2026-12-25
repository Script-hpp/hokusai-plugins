# Hokusai plugins

Extras for [Hokusai Bench](https://github.com/Script-hpp/hokusai-bench) that only some people need. Hokusai ships none of them. You add one yourself, and you can remove it again at any time.

Plugins need a version of Hokusai that has "Add plugin" in Volta under "Tools". It is not released yet.

| Plugin | What it does |
|---|---|
| `remote-model` | Volta works on your laptop, the model runs on a stronger PC of yours |

## Use one

In Volta open "Tools", then "Plugins", then "Add plugin". Or in a terminal:

```bash
bench plugins find
bench plugins add remote-model
bench plugins on remote-model
bench plugins remove remote-model
```

## `remote-model`

The other PC needs Hokusai and an SSH server. SSH has to work without a password, and your laptop must know the PC already. Enter `you@your-pc` as the address. Any way that SSH works is fine: your home network, a VPN, or your own server in between. No particular VPN is needed.

Your files and commands stay on the laptop. Your messages and the files that Volta reads go to the other PC through the SSH connection. When the connection ends, the model there is unloaded.

## Safety

A plugin is Python code with the same rights as Hokusai. There is no sandbox around it. Hokusai reads only this list, and it checks the SHA-256 checksum of every file against `index.json`. That protects against damaged or mixed up files, not against someone who takes over this repository. New versions are loaded only when you click.

## Change a plugin

1. Change it and raise `version` in its `plugin.toml`.
2. Run `python tools/index.py`, commit, and set the tag that it prints.
3. Tests: `python -m pytest tests`, with Hokusai Bench installed in the same Python.

A plugin is a folder with a `plugin.toml` (name, texts, form fields) and a `plugin.py`. The functions it needs are described in `src/atelier/plugins.py` of Hokusai Bench.
