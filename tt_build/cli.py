import argparse
import enum
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from io import BufferedReader
from typing import Any

from tt_build.config import CONFIG_FILENAME, ConfigError, find_config_file, load_config_file, write_template
from tt_build.ignore import IgnoreMatcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s]: %(message)s")
logger = logging.getLogger("tt-build")

class OutputFormat(enum.Enum):
    STORE = "store"
    #ZIP = "zip" # not currently supported, might be added in the future

SUPPORTED_OUTPUT_FORMATS = [format.value for format in OutputFormat]
TEMP_BUILD_DIR = "temp_build"

@dataclass
class Config:
    input_directory: str
    output_directory: str
    output_format: OutputFormat
    # These are files and directories that start with . or _
    # See https://pca.svetikas.lt/docs/reference/technical/loading-order/#ignored_files_and_directories
    exclude_ignored_items: bool = True
    # gitignore-style patterns from tt-build.jsonc, matched against paths relative to the input directory.
    ignore_patterns: list[str] = field(default_factory=list)
    # If False, "strict lua" attributes are removed from JSON files
    strict_lua: bool = False
    # If True, "mute lua": true is added to every JSON object that defines scripts
    mute_lua: bool = True
    # Absolute paths that must never be packed (e.g. the tt-build.jsonc file itself)
    skipped_paths: list[str] = field(default_factory=list)

def optimize_json(config: Config, f: BufferedReader) -> str:
    """Return a string of cleaned JSON of a file."""
    new_lines: list[str] = []
    for raw_bytes in f.readlines():
        try:
            line = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as e:
            logger.exception("Failed decoding", raw_bytes)
            raise e

        in_str = False
        if "//" in line:
            for i, char in enumerate(line):
                if in_str:
                    if char == "\\":
                        continue
                    elif char == "\"":
                        in_str = False
                elif char == "\"":
                    in_str = True
                elif char == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    line = line[0:i]
                    break

        line = re.sub(r'(\"[^\"]*\"\s*:\s*)([^\"\[{\s][^,}\]\"]*[a-zA-Z][^,}\]\"\s]*)(\s*[,}])', r'\1"\2"\3', line)

        # Remove invalid characters
        line = line.replace("﻿", "")
        line = line.replace(";", ",")
        line = line.replace("\t", " ")
        line = line.replace("\r", "")
        line = line.replace("\n", " ")
        line = line.replace(" ", " ")
        line = line.replace(" ", "")

        new_lines.append(line)

    # Handle escaping of slashes
    stack = 0
    in_str = False
    full_string = ''.join(new_lines)
    for i in range(len(full_string)):
        if in_str:
            if full_string[i] == "\"":
                in_str = False
        elif full_string[i] == "\"":
            in_str = True
        elif full_string[i] == "[":
            stack += 1
        elif full_string[i] == "]":
            stack -= 1
            if stack == 0:
                full_string = full_string[0:i + 1]
                break

    # Load data into a list for easier handling
    data: list[dict[str, Any]] = json.loads(full_string)

    for arr_obj in data:
        obj_keys = list(arr_obj.copy().keys())
        plugin_id: str = arr_obj.get("id", "unknown id")
        logger.debug(f"analysing ID: {plugin_id}")

        # Raise exception if privileged tag is detected,
        # as it is deprecated and no longer considered secure
        if "privileged" in obj_keys:
            raise Exception(
                f"Privileged tag detected in plugin {plugin_id}. This tag is deprecated and no longer considered secure." +
                "Please replace it with \"require privileges\": true."
            )

        # Remove strict lua unless the config says to keep it
        if not config.strict_lua and "strict lua" in obj_keys:
            del arr_obj["strict lua"]
            logger.info(f"{plugin_id}: removed strict lua attribute")

        # If any scripts objects are detected, add mute lua (if enabled)
        if config.mute_lua and ("script" in obj_keys or "scripts" in obj_keys):
            arr_obj["mute lua"] = True
            logger.info(f"{plugin_id}: muted Lua")

    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))

def create_archive(
    config: Config,
    manifest: dict[str, Any]
) -> str:
    # Create archive name based on manifest title and version
    archive_name = f"{manifest['title']} {manifest['version']}.zip"

    # Prepare a temporary directory for storing processed JSON
    tmp_build_directory = tempfile.mkdtemp(prefix="tt-build-")

    # List of files to include in the archive, as tuples of (source path, path in the archive).
    files_to_include: list[tuple[str, str]] = []
    files_to_remove_from_archive: list[str] = []

    ignore_matcher = IgnoreMatcher(config.ignore_patterns)

    # Go over each file, optimize it and put it in a zip
    for dirname, dirnames, files in os.walk(config.input_directory):
        # Never descend into the output directory, otherwise previous archives would be packed
        dirnames[:] = [d for d in dirnames if os.path.abspath(os.path.join(dirname, d)) != config.output_directory]
        # Prune ignored directories so they are not walked at all
        dirnames[:] = [
            d for d in dirnames
            if not ignore_matcher.is_ignored(
                os.path.relpath(os.path.join(dirname, d), config.input_directory).replace(os.sep, "/"),
                is_dir=True,
            )
        ]
        for filename in files:
            # Get absolute path of the file
            src_abs_file_path = os.path.join(dirname, filename)

            # Never pack the build configuration itself
            if os.path.abspath(src_abs_file_path) in config.skipped_paths:
                logger.info(f"Ignoring build configuration file: {src_abs_file_path}")
                continue
            # Get relative path of the file to the input directory, so we can preserve the folder structure in the archive
            src_rel_file_path = os.path.relpath(os.path.join(dirname, filename), config.input_directory)
            # Path where the processed file will be stored temporarily before being added to the archive
            temp_file_path = os.path.join(tmp_build_directory, src_rel_file_path)

            # Ignore files matching the gitignore-style patterns
            if ignore_matcher.is_ignored(src_rel_file_path.replace(os.sep, "/")):
                logger.info(f"Ignoring file matching an ignore pattern: {src_abs_file_path}")
                continue

            # Ignore files and directories starting with . or _ if the config option is enabled
            if config.exclude_ignored_items and (filename.startswith(".") or filename.startswith("_") or any(part.startswith(".") or part.startswith("_") for part in src_rel_file_path.split(os.sep))):
                logger.info(f"Ignoring file or directory starting with . or _: {src_abs_file_path}")
                continue

            # Create all missing directories of the relative path in temp build directory
            temp_file_dir = os.path.dirname(temp_file_path)
            if not os.path.exists(temp_file_dir):
                os.makedirs(temp_file_dir)
                logger.debug(f"Created missing temp directory: {temp_file_dir}")

            # If it's a plugin.manifest file and we're in plugin store mode, we can remove thumbnail
            # as the manifest is actually not used in the plugin store and the thumbnail is just a waste of space
            if src_rel_file_path == "plugin.manifest" and config.output_format == OutputFormat.STORE:
                logger.info(f"Optimizing plugin.manifest file: {src_abs_file_path}")
                if "thumbnail" in manifest:
                    # Mark thumbnail for removal from archive
                    thumbnail_path = os.path.join(config.input_directory, manifest["thumbnail"])
                    if os.path.exists(thumbnail_path):
                        files_to_remove_from_archive.append(thumbnail_path)
                    del manifest["thumbnail"]
                    logger.info("Removed thumbnail from plugin.manifest")
                with open(temp_file_path, "w") as f:
                    json.dump(manifest, f, separators=(',', ':'))
                files_to_include.append((temp_file_path, src_rel_file_path))
                continue

            # If it's a JSON file, do some manual optimizations
            if filename.endswith('.json'):
                logger.info(f"Optimizing JSON file: {src_abs_file_path}")
                in_file = open(src_abs_file_path, mode="rb")
                out_file = open(temp_file_path, mode="w")
                _ = out_file.write(optimize_json(config, in_file))
                out_file.close()
                in_file.close()
                files_to_include.append((temp_file_path, src_rel_file_path))
                continue
            files_to_include.append((src_abs_file_path, src_rel_file_path))


    # Open the zip file for writing and add all the files to it, preserving the folder structure
    zf = zipfile.ZipFile(os.path.join(config.output_directory, archive_name), "w")
    for src_path, dst_path in files_to_include:
        if src_path in files_to_remove_from_archive:
            logger.info(f"Skipping file marked for removal: {src_path}")
            continue
        zf.write(filename=src_path, arcname=dst_path)
        logger.info(f"Added file to archive: {dst_path}")
    zf.close()

    # Clean up temporary build directory
    shutil.rmtree(tmp_build_directory)

    return os.path.join(config.output_directory, archive_name)




def _add_input_argument(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        "--input-directory", "-i", type=str,
        default=".",
        help="The directory of the plugin to be processed. Must contain a plugin.manifest file. Default is the current directory.",
    )


def cmd_init(args: argparse.Namespace) -> None:
    """Write the default tt-build.jsonc into the plugin directory."""
    plugin_dir = os.path.abspath(args.input_directory)
    if not os.path.isdir(plugin_dir):
        logger.error(f"Directory {plugin_dir} does not exist.")
        sys.exit(1)
    try:
        path = write_template(plugin_dir, force=args.force)
    except ConfigError as e:
        logger.error(str(e))
        sys.exit(1)
    logger.info(f"Created {path}")


def cmd_build(args: argparse.Namespace) -> None:
    try:
        output_format = OutputFormat(args.output_format)
    except ValueError:
        logger.error(f"Unsupported output format: {args.output_format}. Supported formats are: " + ", ".join(SUPPORTED_OUTPUT_FORMATS))
        sys.exit(1)

    # Get plugin directory and check if it exists
    plugin_dir: str = os.path.abspath(args.input_directory)
    if not os.path.exists(plugin_dir):
        logger.error(f"Directory {plugin_dir} does not exist.")
        sys.exit(1)

    # Read manifest and check if it exists
    manifest_path = os.path.join(plugin_dir, "plugin.manifest")
    if not os.path.exists(manifest_path):
        logger.error(f"Manifest file {manifest_path} does not exist.")
        sys.exit(1)

    # Read manifest and check if it's a valid JSON object
    with open(manifest_path, "r") as f:
        manifest = json.load(f)
        if not isinstance(manifest, dict):
            logger.error(f"Manifest file {manifest_path} should be a JSON object.")
            sys.exit(1)

    # Locate the build configuration
    config_path: str | None
    if args.config:
        config_path = os.path.abspath(args.config)
        if not os.path.isfile(config_path):
            logger.error(f"Config file {config_path} does not exist.")
            sys.exit(1)
    else:
        config_path = find_config_file(plugin_dir)

    ignore_patterns: list[str] = []
    if config_path:
        try:
            ignore_patterns = load_config_file(config_path).ignore
        except ConfigError as e:
            logger.error(str(e))
            sys.exit(1)
        logger.info(f"Loaded build configuration: {config_path}")
    else:
        logger.warning(f"No {CONFIG_FILENAME} found, nothing will be ignored. Run `tt-build init` to create one with recommended defaults.")

    # Create output directory if it doesn't exist
    output_dir: str = os.path.abspath(args.output_directory)
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    config = Config(
        input_directory=plugin_dir,
        output_directory=output_dir,
        output_format=output_format,
        ignore_patterns=ignore_patterns,
    )
    # The config file sits in the plugin directory and must not end up in the archive
    config.skipped_paths.append(os.path.join(plugin_dir, CONFIG_FILENAME))
    if config_path:
        config.skipped_paths.append(config_path)

    logger.info(f"Processing plugin: {manifest['title']} (version {manifest['version']})")
    archive_path = create_archive(config, manifest)
    logger.info(f"Archive created at: {archive_path}")
    # Print out manifest content so it can be cleanly copy-pasted to the plugin store
    logger.info("Plugin Version: %s", manifest["version"])
    logger.info("Plugin Name: %s", manifest["title"])
    logger.info("Plugin Description: %s", manifest["text"])
    logger.info("Plugin Thumbnail Path: %s", manifest["thumbnail"] if "thumbnail" in manifest else "No thumbnail")
    if "min version" in manifest:
        logger.info("Plugin Minimum TheoTown Version: %s", manifest["min version"])


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(
        description="A tool to produce optimized plugin archives for TheoTown.",
        epilog="Running tt-build without a command is the same as `tt-build build`.",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="{build,init}")

    build_parser = subparsers.add_parser("build", help="Build an optimized plugin archive (default command).")
    _add_input_argument(build_parser)
    _ = build_parser.add_argument(
        "--config", "-c", type=str,
        default=None,
        help=f"Path to a build configuration file. Default is {CONFIG_FILENAME} in the plugin directory, if it exists.",
    )
    _ = build_parser.add_argument(
        "--output-directory", "-o", type=str,
        default="output",
        help="The directory where the optimized plugin archive will be saved. Default is 'output'.",
    )
    _ = build_parser.add_argument(
        "--output-format", "-f", type=str,
        default=OutputFormat.STORE.value,
        help="The format of the output archive. Supported formats are: " + ", ".join(SUPPORTED_OUTPUT_FORMATS) + ". Default is 'store'.",
    )
    build_parser.set_defaults(func=cmd_build)

    init_parser = subparsers.add_parser("init", help=f"Create a {CONFIG_FILENAME} with recommended defaults in the plugin directory.")
    _add_input_argument(init_parser)
    _ = init_parser.add_argument("--force", action="store_true", help=f"Overwrite an existing {CONFIG_FILENAME}.")
    init_parser.set_defaults(func=cmd_init)

    # Keep `tt-build -i ... -o ...` working
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args or raw_args[0] not in ("build", "init", "-h", "--help"):
        raw_args.insert(0, "build")

    args = parser.parse_args(raw_args)
    args.func(args)

if __name__ == "__main__":
    main()
