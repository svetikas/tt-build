# tt-build

A tool to produce optimized plugin archives for TheoTown. Primarily used by DSA.

## Features

- **JSON Optimization**: Removes comments, cleans formatting, and minimizes JSON files
- **Smart File Filtering**: Automatically excludes development files and directories, thumbnail files
- **JSON Attribute Handling**: Automatically changes Lua-related attributes
- **ZIP Archive Creation**: Packages plugins into ready-to-distribute archives

## Installation

Clone the repository:

```bash
git clone https://github.com/JustAnyones/tt-build.git
cd tt-build
```

Requirements:
- Python 3.12 or higher
- pydantic 2 (installed automatically with the package)

Build and install:

```bash
python -m build --wheel --no-isolation
python -m installer dist/*.whl
```

## Usage

After installation, create a configuration for your plugin once, then build:

```bash
tt-build init -i ~/TheoTown/plugins/dsa
tt-build build -i ~/TheoTown/plugins/dsa -o ~/TheoTown/exported-plugins
```

`build` is the default command, so `tt-build -i ... -o ...` works too. Or run directly without installation
(requires `pydantic`):

```bash
python tt_build/cli.py -i ~/TheoTown/plugins/dsa -o ~/TheoTown/exported-plugins
```

### `tt-build build`

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--input-directory` | `-i` | `.` | Directory of the plugin to be processed (must contain plugin.manifest) |
| `--output-directory` | `-o` | `output` | Directory where the optimized archive will be saved |
| `--output-format` | `-f` | `store` | Output archive format (currently only `store` is supported) |
| `--config` | `-c` | `tt-build.jsonc` in the input directory | Path to a build configuration file |

### `tt-build init`

Writes a `tt-build.jsonc` with the recommended defaults into the plugin directory.

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--input-directory` | `-i` | `.` | Plugin directory to create the file in |
| `--force` | | | Overwrite an existing `tt-build.jsonc` |

## Configuration (`tt-build.jsonc`)

tt-build detects a `tt-build.jsonc` in the root of your plugin (next to `plugin.manifest`). It is JSON with comments:
`//` and `/* */` comments and trailing commas are allowed. The file is validated with pydantic, so unknown options and
wrongly typed values are reported as errors. It is never included in the archive.

The only supported option is `ignore`: a list of gitignore-style patterns for files that should stay out of the archive.

### Ignore patterns

Patterns use [gitignore syntax](https://git-scm.com/docs/gitignore#_pattern_format), matched against paths relative
to the plugin root:

- `*.psd` matches at any depth; a pattern containing a `/` (like `art/*.psd` or `/notes.txt`) is anchored to the plugin root
- a trailing `/` matches directories only (`Sources/`)
- `*`, `?`, `[a-z]`, `**/foo`, `foo/**` and `a/**/b` work as in git
- `!pattern` re-includes a path; the last matching pattern wins
- files inside an ignored directory cannot be re-included
- `#` starts a comment, `\#` and `\!` match a literal `#` / `!`

## Actions performed

### JSON Optimization

The tool performs several optimizations on JSON files:

1. **Comment Removal**: Strips `//` style comments while preserving strings
2. **Format Cleaning**: Removes invalid characters, normalizes whitespace
3. **Value Quoting**: Ensures unquoted values are properly quoted
4. **Attribute Management**:
   - Removes deprecated `privileged` tags (throws error if found)
   - Removes `strict lua` attributes
   - Automatically adds `mute lua: true` for plugins with scripts

### File Filtering

tt-build always excludes:

- Files and directories starting with `.` or `_` (TheoTown ignores them too)
- `tt-build.jsonc` and the output directory
- Thumbnail files that are specified in the plugin manifest, if running in store mode

Everything else is controlled by the `ignore` patterns in `tt-build.jsonc`.

### Output Formats

- **store**: Optimized for plugin store distribution
  - Removes thumbnail references from plugin.manifest
  - Excludes thumbnail files from archive

## Output

The tool creates a ZIP archive named:
```
{plugin_title} {plugin_version}.zip
```

For example: `My Awesome Plugin 1.zip`
