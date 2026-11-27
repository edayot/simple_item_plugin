import random
from beet import Context, Language, Generator
from simple_item_plugin.types import Lang, TranslatedString, NAMESPACE
from typing import Union, Optional, Self, Iterable, Protocol, Any, Literal, runtime_checkable
from pydantic import BaseModel
from nbtlib import Compound, Byte, Short, Int, Long, Double, String, List as NbtList, serialize_tag
from nbtlib.tag import Base as NbtBase
from model_resolver import Item as ModelResolverItem
import logging

logger = logging.getLogger("simple_item_plugin")


def generate_uuid() -> list[int]:
    return [
        random.randint(0, 0xFFFFFFFF),
        random.randint(0, 0xFFFFFFFF),
        random.randint(0, 0xFFFFFFFF),
        random.randint(0, 0xFFFFFFFF),
    ]


def export_translated_string(ctx: Union[Context, Generator], translation: TranslatedString):
    # create default languages files if they don't exist
    for lang in Lang:
        if lang.namespaced not in ctx.assets.languages:
            ctx.assets.languages[lang.namespaced] = Language({})

    for lang, translate in translation[1].items():
        ctx.assets.languages[f"{NAMESPACE}:{lang.value}"].data[
            translation[0]
        ] = translate


class SimpleItemPluginOptions(BaseModel):
    generate_guide: bool = True
    disable_guide_cache: bool = False
    add_give_all_function: bool = True
    item_for_pack_png: Optional[str] = None
    license_path: Optional[str] = None
    readme_path: Optional[str] = None
    items_on_first_page: bool = False
    creator: Optional[str] = None
    prefix_namespace_with_creator: bool = False
    # a bare path is relative to the project namespace, see `resolve_function`
    tick_function: str = "impl/tick"
    load_function: str = "impl/load"

    # write {<version_key>: {version: {major, minor, patch}}} in the custom_data of every item,
    # at build time, instead of copying it from a storage with an item modifier
    item_version: bool = False
    version_key: Optional[str] = None

    # smithed.ignore on the items based on a vanilla item that has a use
    # (https://docs.smithed.dev/conventions/tag-specification)
    smithed_ignore: bool = False

    # unjank creative mode tabs (https://github.com/Smithed-MC/unjank)
    creative_tab: bool = False
    creative_tab_mode: Literal["single", "per_group"] = "single"

    def resolve_function(self, path: str) -> str:
        """`impl/tick` -> `<namespace>:impl/tick`, a path that has a namespace is kept"""
        if ":" in path:
            return path
        return f"{NAMESPACE}:{path}"

    @property
    def tick_function_id(self) -> str:
        return self.resolve_function(self.tick_function)

    @property
    def load_function_id(self) -> str:
        return self.resolve_function(self.load_function)


def real_ctx(ctx: Union[Context, Generator]) -> Context:
    if isinstance(ctx, Generator):
        return ctx.ctx
    return ctx


def parse_version(ctx: Context) -> tuple[int, int, int]:
    major, minor, patch = (int(part) for part in ctx.project_version.split("."))
    return major, minor, patch


def version_custom_data(ctx: Context, opts: SimpleItemPluginOptions) -> dict[str, Any]:
    """The version of the pack as stored in the custom_data of an item.

    The values are real `Int`: the format stays the one the items had when the version was
    copied from a storage, so the items already in the worlds keep matching
    `custom_data~{<key>:{version:{major:2}}}`.
    """
    major, minor, patch = parse_version(ctx)
    return {
        opts.version_key or str(NAMESPACE): {
            "version": {"major": Int(major), "minor": Int(minor), "patch": Int(patch)}
        }
    }


def deep_merge(base: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """`other` merged in `base`, like `set_custom_data` does it (compounds are merged)"""
    for key, value in other.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def json_to_nbt(value: Any) -> NbtBase:
    """A json value as the game reads it in a loot table (DFU's `JsonOps` -> `NbtOps`).

    A whole number becomes the smallest of byte, short, int, long. Tags that are already
    nbt (the version for example) are kept as they are.
    """
    if isinstance(value, NbtBase):
        return value
    if isinstance(value, bool):
        return Byte(int(value))
    if isinstance(value, int):
        if -(2**7) <= value < 2**7:
            return Byte(value)
        if -(2**15) <= value < 2**15:
            return Short(value)
        if -(2**31) <= value < 2**31:
            return Int(value)
        return Long(value)
    if isinstance(value, float):
        return Double(value)
    if isinstance(value, str):
        return String(value)
    if isinstance(value, dict):
        return Compound({k: json_to_nbt(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return NbtList([json_to_nbt(v) for v in value])
    raise TypeError(f"Can't convert {value!r} to nbt")


def custom_data_snbt(custom_data: dict[str, Any]) -> str:
    return serialize_tag(json_to_nbt(custom_data))


_DEFAULT = object()

class Registry(BaseModel):
    class Config: 
        arbitrary_types_allowed = True
        protected_namespaces = ()
    id: str
    __soft_new__ = False

    @classmethod
    def _registry_bases_class(cls) -> set[type]:
        res = []
        res.append(cls)
        for base in cls.__mro__:
            res.append(base)
            if base is Registry:
                break
        return set(res)
    
    @classmethod
    def _registry_base_class(cls) -> type:
        for base in cls.__mro__:
            if Registry in base.__bases__:
                return base
        raise TypeError(f"{cls} is not a subclass of {Registry}")

    def export(self, ctx: Union[Context, Generator], *args,  **kwargs) -> Self:
        ctx = real_ctx(ctx)
        bases_cls = self._registry_bases_class()
        for base_cls in bases_cls:
            ctx.meta.setdefault("registry", {}).setdefault(id(base_cls), {})
            if self.__soft_new__ and self.id in ctx.meta["registry"][id(base_cls)]:
                return ctx.meta["registry"][id(base_cls)][self.id]
            assert self.id not in ctx.meta["registry"][id(base_cls)], f"Registry {self.id} already exists"
            ctx.meta["registry"][id(base_cls)][self.id] = self
        return self
    
    @classmethod
    def get(cls, ctx: Union[Context, Generator], id_: str, *, default: object = _DEFAULT) -> Self:
        ctx = real_ctx(ctx)
        base_cls = cls._registry_base_class()
        ctx.meta.setdefault("registry", {}).setdefault(id(base_cls), {})
        if default is _DEFAULT:
            return ctx.meta["registry"][id(base_cls)][id_]
        return ctx.meta["registry"][id(base_cls)].get(id_, default)
    
    @classmethod
    def iter_items(cls, ctx: Union[Context, Generator]) -> Iterable[tuple[str, Self]]:
        ctx = real_ctx(ctx)
        ctx.meta.setdefault("registry", {}).setdefault(id(cls._registry_base_class()), {})
        return ctx.meta["registry"][id(cls._registry_base_class())].items()
    
    @classmethod
    def iter_values(cls, ctx: Union[Context, Generator]) -> Iterable[Self]:
        return list(v for _, v in cls.iter_items(ctx))
    
    @classmethod
    def iter_keys(cls, ctx: Union[Context, Generator]) -> Iterable[str]:
        return list(k for k, _ in cls.iter_items(ctx))
        
@runtime_checkable
class ItemProtocol(Protocol):
    id: str
    page_index: Optional[int] = None
    char_index: Optional[int] = None
    
    additional_pages: Optional[list[Any]] = None

    @property
    def guide_description(self) -> Optional[TranslatedString]: ...

    @property
    def minimal_representation(self) -> dict[str, Any]: raise NotImplementedError()


    def to_nbt(self, ctx: Context, i: int) -> Compound: raise NotImplementedError()

    def result_command(self, count: int, type : str = "block", slot : int = 16) -> str: raise NotImplementedError()

    def to_model_resolver(self, ctx: Context) -> ModelResolverItem: raise NotImplementedError

        
