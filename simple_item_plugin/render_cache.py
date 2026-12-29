"""A cache for the renders of the items (the guide icons and pack.png).

Rendering is the only slow part of the guide, the pages, the font and the translations are
generated at every build. A render is cached on its own, under a key made of everything it
depends on, so a change is never missed and a failed build can't leave a half written cache.
"""

from beet import Atlas, Blockstate, Context, ItemModel, Model, ResourcePack, Texture, TextureMcmeta
from model_resolver.pack_getter import PackGetter, PackGetterLookup
from model_resolver.render import Render
from simple_item_plugin.types import NAMESPACE
from simple_item_plugin.utils import ItemProtocol, logger
from weld_deps.main import DepsConfig, ResolvedDep, remove_duplicates
from importlib import metadata
from pathlib import Path
import hashlib
import json
import model_resolver

# bump it when the way the renders are made or cached changes
RENDER_CACHE_VERSION = 1

CACHE_NAME = "simple_item_plugin_renders"

# what a render reads in the resource pack
RENDER_FILE_TYPES = (Model, ItemModel, Texture, TextureMcmeta, Blockstate, Atlas)


def _package_fingerprint(module) -> str:
    """The code of a package: the version isn't enough, the plugins are often installed from a
    branch (editable) where the version doesn't change between two commits."""
    root = Path(module.__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        digest.update(path.relative_to(root).as_posix().encode())
        if path.suffix == ".py":
            digest.update(path.read_bytes())
        else:
            digest.update(str(path.stat().st_size).encode())
    return digest.hexdigest()


def _content(file) -> bytes:
    content = file.get_content()
    if isinstance(content, str):
        return content.encode()
    if isinstance(content, bytes):
        return content
    return json.dumps(content, sort_keys=True, default=str).encode()


def dependency_assets(ctx: Context) -> ResourcePack:
    """The assets of the dependencies that are not merged in the pack.

    With `weld_deps.enabled: false` (a release without its dependencies), the guide still shows
    their items, crafter's table for example. The renders read these assets, the pack that is
    built doesn't get them.
    """
    opts = ctx.validate("weld_deps", DepsConfig)
    if opts.enabled:
        return ResourcePack()
    # resolved only once per build: the guide and pack.png both render items
    if "simple_item_plugin_dependency_assets" not in ctx.meta:
        resolved: list[ResolvedDep] = []
        for deps in (opts.deps_dict(), opts.plugin_deps_dict()):
            for id, dep in deps:
                opts.resolve(ctx, resolved, id, dep)
        assets = ResourcePack()
        for dep in sorted(remove_duplicates(resolved), key=lambda dep: dep.name):
            path, _ = dep.download(ctx)
            if path:
                assets.merge(ResourcePack(path=str(path)))
        ctx.meta["simple_item_plugin_dependency_assets"] = assets
    return ctx.meta["simple_item_plugin_dependency_assets"]


def assets_fingerprint(ctx: Context) -> str:
    """Everything that a render can read: the resource pack and the dependencies.

    The dependencies (crafter, custom blocks...) are merged in the pack before the guide is
    generated, or read next to it: in both cases a new version of one of them changes the
    fingerprint.
    """
    digest = hashlib.sha256()
    render_prefix = f"{NAMESPACE}:render/"
    # the pack overrides its dependencies
    files = {
        (path, type(file).__name__): file
        for assets in (dependency_assets(ctx), ctx.assets)
        for path, file in assets.all()
    }
    for (path, _), file in sorted(files.items(), key=lambda entry: entry[0]):
        if not isinstance(file, RENDER_FILE_TYPES):
            continue
        # the renders of this very build are an output, not an input
        if path.startswith(render_prefix):
            continue
        digest.update(path.encode())
        digest.update(type(file).__name__.encode())
        digest.update(hashlib.sha256(_content(file)).digest())
    return digest.hexdigest()


def global_fingerprint(ctx: Context) -> str:
    getter = PackGetter.from_context(ctx)
    try:
        model_resolver_version = metadata.version("model-resolver")
    except metadata.PackageNotFoundError:
        model_resolver_version = "unknown"
    parts = {
            "cache": RENDER_CACHE_VERSION,
            "minecraft": getter.version if hasattr(getter, "version") else str(ctx.minecraft_version),
            "options": getter.opts.model_dump(mode="json"),
            "model_resolver": [model_resolver_version, _package_fingerprint(model_resolver)],
            "assets": assets_fingerprint(ctx),
    }
    return json.dumps(parts, sort_keys=True, default=str)


def render_key(ctx: Context, item: ItemProtocol, fingerprint: str) -> str:
    resolved = item.to_model_resolver(ctx)
    description = json.dumps(
        resolved.model_dump(mode="json", exclude_none=True), sort_keys=True, default=str
    )
    return hashlib.sha256((fingerprint + description).encode()).hexdigest()


def render_items(
    ctx: Context,
    entries: list[tuple[ItemProtocol, str]],
    use_cache: bool = True,
):
    """Renders the items, `entries` is a list of `(item, path of the texture)`.

    The textures are written in `ctx.assets.textures`. Only the renders that aren't cached
    are done. An animated item (a glint) is rendered as one static frame: the guide shows
    pictures.
    """
    cache = ctx.cache[CACHE_NAME]
    fingerprint = global_fingerprint(ctx) if use_cache else ""

    used: list[str] = ctx.meta.setdefault("simple_item_plugin_render_cache_used", [])
    pending: list[tuple[str, str]] = []
    render = Render(ctx)
    render.getter._static_lookup = PackGetterLookup(assets=dependency_assets(ctx))
    render.getter.lookups = ["_ctx", "_static_lookup", "_vanilla"]
    for item, path in entries:
        key = render_key(ctx, item, fingerprint) if use_cache else ""
        file = cache.directory / f"{key}.png"
        if use_cache and file.exists():
            ctx.assets.textures[path] = Texture(file.read_bytes())
            used.append(file.name)
            continue
        render.add_item_task(
            item.to_model_resolver(ctx), path_ctx=path, animation_mode="one_file"
        )
        pending.append((path, key))

    logger.info(f"Item renders: {len(entries) - len(pending)} cached, {len(pending)} to render")
    if pending:
        render.run()
        for path, key in pending:
            if path not in ctx.assets.textures:
                raise RuntimeError(
                    f"The render of {path} produced no texture "
                    "(an animated render is a folder, check the item)"
                )
            if use_cache:
                # a file is written only once the whole render succeeded
                file = cache.directory / f"{key}.png"
                file.write_bytes(_content(ctx.assets.textures[path]))
                used.append(file.name)


def prune_render_cache(ctx: Context):
    """Deletes the renders that no item of this build uses anymore (call it once, at the end)"""
    used = set(ctx.meta.get("simple_item_plugin_render_cache_used", []))
    if not used:
        return
    for file in ctx.cache[CACHE_NAME].directory.glob("*.png"):
        if file.name not in used:
            file.unlink()
