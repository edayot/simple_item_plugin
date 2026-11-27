"""Creative mode tabs for the items, with Smithed's unjank (https://github.com/Smithed-MC/unjank).

unjank reads two resource types in the data packs, both reloadable:
 - `unjank/item_source`: where an item comes from (an item template, a loot table, a group)
 - `unjank/creative_tab`: the icon, the title and the sources of a tab
and the tags `minecraft:tags/unjank/item_source/<vanilla tab>` that add sources to the vanilla tabs.

An `Item` is written as `unjank:item`: its components are known at build time, so the tab doesn't
depend on a loot table (unjank rolls it once at the server start, with an empty loot context,
and keeps its first stack). An `ExternalItem` only has a loot table, it is a `unjank:loot`.
"""

from beet import Context, JsonFile, TagFile, NamespaceFileScope
from typing import Any, ClassVar, Optional
from simple_item_plugin.crafting import ExternalItem, VanillaItem
from simple_item_plugin.item import Item, ItemGroup
from simple_item_plugin.types import NAMESPACE
from simple_item_plugin.utils import ItemProtocol, SimpleItemPluginOptions, custom_data_snbt, logger

VANILLA_TABS = (
    "building_blocks", "colored_blocks", "natural_blocks", "functional_blocks",
    "redstone_blocks", "tools_and_utilities", "combat", "food_and_drinks",
    "ingredients", "spawn_eggs", "op_blocks",
)


class UnjankItemSource(JsonFile):
    scope: ClassVar[NamespaceFileScope] = ("unjank", "item_source")
    extension: ClassVar[str] = ".json"


class UnjankCreativeTab(JsonFile):
    scope: ClassVar[NamespaceFileScope] = ("unjank", "creative_tab")
    extension: ClassVar[str] = ".json"


class UnjankItemSourceTag(TagFile):
    scope: ClassVar[NamespaceFileScope] = ("tags", "unjank", "item_source")


def register_file_types(ctx: Context):
    for file_type in (UnjankItemSource, UnjankCreativeTab, UnjankItemSourceTag):
        if file_type not in ctx.data.extend_namespace:
            ctx.data.extend_namespace.append(file_type)


def slug(id_: str) -> str:
    return id_.replace(":", "/").replace(".", "_")


def icon_of(ctx: Context, item: ItemProtocol) -> dict[str, Any]:
    """The icon of a tab: the item with the components that its model reads (the drawers choose
    their model from the container), not its name nor its lore."""
    if isinstance(item, Item):
        components = {
            key: value
            for key, value in item.build_components(ctx).items()
            if key not in ("minecraft:item_name", "minecraft:lore")
        }
        components["minecraft:custom_data"] = custom_data_snbt(components["minecraft:custom_data"])
        return {"id": item.base_item, "components": components}
    if isinstance(item, ExternalItem):
        # the representation is what the guide renders: it has the components of the model
        representation = item.minimal_representation
        components = {
            key: value
            for key, value in representation.get("components", {}).items()
            if key not in ("minecraft:item_name", "minecraft:lore")
        }
        components.setdefault("minecraft:item_model", item.item_model)
        return {"id": representation.get("id", item.base_item), "components": components}
    if isinstance(item, VanillaItem):
        return {"id": item.id}
    return {"id": item.minimal_representation["id"]}


def item_template(ctx: Context, item: Item) -> dict[str, Any]:
    components = item.build_components(ctx)
    # snbt: a json number would be a byte, the version must stay an int
    components["minecraft:custom_data"] = custom_data_snbt(components["minecraft:custom_data"])
    if item.id == "guide":
        # the book is filled by an item modifier, the item of the tab has to come with its pages
        # (its version is the current one, nothing would fill it afterwards)
        pages = ctx.meta.get("simple_item_plugin_guide", {}).get("pages")
        if pages:
            components["minecraft:written_book_content"] = {
                "title": "Guide",
                "author": str(ctx.project_author),
                "pages": pages,
                "resolved": False,
            }
    return {"id": item.base_item, "components": components}


def item_source(ctx: Context, item: ItemProtocol, after: Optional[str] = None) -> Optional[dict[str, Any]]:
    source: dict[str, Any]
    if isinstance(item, Item):
        source = {"type": "unjank:item", "item": item_template(ctx, item)}
    elif isinstance(item, ExternalItem):
        source = {"type": "unjank:loot", "loot": item.loot_table_path}
    else:
        return None
    if after:
        source["after"] = {"items": after}
    return source


def add_source(ctx: Context, path: str, item: ItemProtocol, after: Optional[str] = None) -> Optional[str]:
    source = item_source(ctx, item, after)
    if source is None:
        return None
    ctx.data[UnjankItemSource][path] = UnjankItemSource(source)
    return path


def add_tab(ctx: Context, name: str, title: dict[str, Any], icon: ItemProtocol, items: list[ItemProtocol]):
    sources = [
        path
        for item in items
        if (path := add_source(ctx, f"{NAMESPACE}:items/{slug(item.id)}", item)) is not None
    ]
    if not sources:
        return
    ctx.data[UnjankCreativeTab][f"{NAMESPACE}:{name}"] = UnjankCreativeTab({
        "icon": icon_of(ctx, icon),
        "title": title,
        "items": sources,
    })


def generate_creative_tab(ctx: Context, opts: SimpleItemPluginOptions):
    register_file_types(ctx)
    groups = list(ItemGroup.iter_values(ctx))
    grouped: list[ItemProtocol] = [item for group in groups for item in group.items_list]
    # the items that are not in a group come last
    others = [item for item in Item.iter_values(ctx) if item not in grouped]

    if opts.creative_tab_mode == "per_group" and groups:
        for group in groups:
            title_key = group.name[0] or f"{NAMESPACE}.name"
            add_tab(
                ctx, slug(group.id), {"translate": title_key},
                group.item_icon or group.items_list[0], list(group.items_list),
            )
        if others:
            add_tab(ctx, "other", {"translate": f"{NAMESPACE}.name"}, others[0], others)
    else:
        everything = [*grouped, *others]
        if everything:
            icon = next((g.item_icon for g in groups if g.item_icon), everything[0])
            add_tab(ctx, NAMESPACE.id or str(NAMESPACE), {"translate": f"{NAMESPACE}.name"}, icon, everything)

    # the vanilla tabs
    for item in Item.iter_values(ctx):
        if not item.vanilla_tab:
            continue
        if item.vanilla_tab not in VANILLA_TABS:
            raise ValueError(f"Item {item.id}: `{item.vanilla_tab}` is not a vanilla creative tab ({', '.join(VANILLA_TABS)})")
        path = add_source(ctx, f"{NAMESPACE}:vanilla/{slug(item.id)}", item, item.tab_after)
        if path:
            ctx.data[UnjankItemSourceTag].setdefault(f"minecraft:{item.vanilla_tab}").add(path)
    logger.info("Creative tab(s) generated for unjank")
