# Runnable Uypos (`uypos/`)

Drop runnable `.uypo` scripts, apps, project folders (`start.uypo`), or `World_Manifest.json` worlds here so the Uypocessor Boot Launcher discovers them automatically.

Add optional leading metadata comments to any `.uypo` file:

```uypo
// @uypo-kind: app
// @uypo-title: My Custom Tool
// @uypo-description: Short summary shown in the boot launcher.
// @uypo-kernel: strict
// @uypo-tags: modeling, custom
```

Files marked `// @uypo-kind: dictionary` are treated as libraries rather than runnable Uypos.
