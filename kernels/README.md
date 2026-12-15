# Uypocessor Kernels

Each subfolder under `kernels/` defines a selectable runtime profile (`kernel_manifest.json`). The root `kernel/` folder remains the default `general` kernel.

| Kernel ID | Mode | LLM Default | Purpose |
| --- | --- | --- | --- |
| `general` (`kernel/`) | `hybrid_option_c` | `ollama` (`ornith-1.5:9b`) | General Uypocode execution, adjudication, verified narration, and note revisiting |
| `strict` | `strict_deterministic` | `none` | Pure offline deterministic Uypocode, atomic transactions, and audits |
| `builder` | `builder_v7` | `ollama` (`ornith-1.5:9b`) | Dictionary/add-on authoring guided by `Dictionary_of_Dictionaries` and isolated validation |
| `world` | `world_narrator` | `ollama` (`ornith-1.5:9b`) | Interactive worlds, `World_Manifest.json` bundles, and RPG/simulation narration |
| `inquiry` | `research_inquiry` | `ollama` (`ornith-1.5:9b`) | Evidence, epistemics, memory, and expanded chunk digestion |

## Adding a new kernel

Create `kernels/<id>/kernel_manifest.json` (or use the Boot Launcher's **Create Add-on** option). Any omitted prompt or `kernel_module` automatically inherits from `kernel/`.

Launch with:

```sh
python -m uypocessor --boot --kernel strict
python -m uypocessor --home . --kernel world --load path/to/World_Manifest.json
```
