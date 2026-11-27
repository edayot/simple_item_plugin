from beet import Context, configurable, Function, TextFile
from beet.toolchain.context import Pipeline
from simple_item_plugin.crafting import ExternalItem, VanillaItem
from simple_item_plugin.types import NAMESPACE, AUTHOR
from simple_item_plugin.utils import export_translated_string, Lang, SimpleItemPluginOptions, logger
from simple_item_plugin.guide import Guide, guide
from simple_item_plugin.versioning import beet_default as versioning
from simple_item_plugin.item import Item
from simple_item_plugin.conventions import add_pack_id
from simple_item_plugin.creative_tab import generate_creative_tab, register_file_types
from simple_item_plugin.render_cache import render_items, prune_render_cache
from mecha import beet_default as mecha
from weld_deps.contrib import mecha_auto_include
from weld_deps.main import merge_plugin_deps
import pathlib


def check_plugin_order(ctx: Context):
    """simple_item_plugin generates code and assets that mecha has to compile and that the
    guide renders: a plugin that already compiled the packs (or merged the dependencies of
    the plugins) can't be fixed afterwards, and its result would silently miss them."""
    plugins = ctx.inject(Pipeline).plugins
    if mecha in plugins:
        raise RuntimeError(
            "mecha already compiled the packs before simple_item_plugin ran, what it generates "
            "would never be compiled. Remove `mecha` from `require`, simple_item_plugin requires "
            "it at the right moment (`mcward.mecha` and `bolt` can stay)."
        )


@configurable("simple_item_plugin", validator=SimpleItemPluginOptions)
def beet_default(ctx: Context, opts: SimpleItemPluginOptions):
    """The order is explicit, it does not depend on what the project requires:

    before the plugins of the project
      1. the dependencies that the project declares are merged: the guide renders their items
         (crafter's table), so their assets have to be there
      2. the plugins can register the dependencies they need (`PluginDepsHolder`)
    after the plugins of the project
      3. give_all, guide (renders, font, pages), creative tab, conventions
      4. versioning (renames the paths), jinja, mecha
      5. the dependencies that the plugins needed and that were not declared are merged
      6. pack.png
    """
    check_plugin_order(ctx)
    NAMESPACE.set(ctx.project_id)
    AUTHOR.set(ctx.project_author)

    # binds PluginDepsHolder to this context, whatever the project requires
    ctx.require(mecha_auto_include.require)
    register_file_types(ctx)
    ctx.require("weld_deps")

    project_name = "".join([
        word.capitalize()
        for word in ctx.project_name.split("_")
    ])
    export_translated_string(ctx, (f"{NAMESPACE}.name", {Lang.en_us: project_name, Lang.fr_fr: project_name}))
    if opts.license_path:
        path = pathlib.Path(opts.license_path)
        ctx.data.extra[path.name] = TextFile(path.read_text())
    if opts.readme_path:
        path = pathlib.Path(opts.readme_path)
        ctx.data.extra[path.name] = TextFile(path.read_text())

    ctx.data.functions.setdefault(opts.load_function_id).prepend(f"scoreboard objectives add {NAMESPACE}.math dummy")

    yield

    if opts.add_give_all_function:
        ctx.data.functions[f"{NAMESPACE}:impl/give_all"] = Function()
        for item in Item.iter_values(ctx):
            ctx.data.functions[f"{NAMESPACE}:impl/give_all"].append(
                f"loot give @s loot {item.loot_table_path}"
            )
    ctx.require(guide)
    if opts.creative_tab:
        generate_creative_tab(ctx, opts)
    add_pack_id(ctx)

    ctx.require(versioning)
    ctx.require("beet.contrib.render")
    ctx.require(mecha)
    ctx.require("weld_deps.contrib.mecha_auto_include.pipeline")
    merge_plugin_deps(ctx)

    make_pack_png(ctx, opts)
    prune_render_cache(ctx)


def make_pack_png(ctx: Context, opts: SimpleItemPluginOptions):
    if not opts.item_for_pack_png:
        return
    item = Item.get(
        ctx,
        opts.item_for_pack_png,
        default=ExternalItem.get(
            ctx,
            opts.item_for_pack_png,
            default=VanillaItem.get(ctx, opts.item_for_pack_png, default=None)
        )
    )
    if item is None:
        logger.warning(f"Item {opts.item_for_pack_png} not found, using default pack.png")
        return
    path = Guide.item_to_render(item)
    if not path in ctx.assets.textures:
        render_items(ctx, [(item, path)], use_cache=not opts.disable_guide_cache)
    tex = ctx.assets.textures[path]
    ctx.data.extra["pack.png"] = tex
    ctx.assets.extra["pack.png"] = tex
