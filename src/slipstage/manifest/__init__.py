# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The manifest model, read from slipstage.yaml. It describes one system built on one base.

Example ``slipstage.yaml``:

.. code-block:: yaml

   name: zarya
   description: a desktop
   version: 1.0
   license: GPL-3.0-or-later
   from:
     distro: debian
     release: lts
   arch: amd64
   build:
     tools:
       plugin: apt
       packages:
         - git
"""

import re
from functools import cached_property
from pathlib import PurePosixPath
from typing import Self

from license_expression import ExpressionError, get_spdx_licensing
from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError
from ruamel.yaml import YAML
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from slugify import slugify

from slipstage.enums import Arch, PluginName
from slipstage.errors import InvalidManifestError, Loc, Problem
from slipstage.manifest.base import Model
from slipstage.manifest.links import Links
from slipstage.manifest.requirements import Requirements
from slipstage.manifest.source import Source
from slipstage.manifest.steps import AnyStep, AptStep, DnfStep, FlatpakStep, PacmanStep, SnapStep, Step, StepName


class Manifest(Model):
    """
    A parsed slipstage.yaml, describing the system, its base and its steps.
    """

    # Require a letter or digit so the name always has a slug
    name: str = Field(max_length=100, pattern=r"[A-Za-z0-9]")
    # UAPI.10's characters, without the underscore that separates it from the name in image file names
    version: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9.~^-]+$",
        description="also a tag when pushed",
    )
    summary: str | None = Field(default=None, min_length=1, max_length=79, description="one line")
    description: str
    license: str | None = Field(default=None, description="an SPDX expression")
    keywords: list[str] = Field(default_factory=list, description="more words for a store's search to find it by")
    links: Links = Field(default_factory=Links)
    logo: PurePosixPath | None = Field(default=None, description="the picture stores show, next to slipstage.yaml")
    requirements: Requirements = Field(default_factory=Requirements)
    from_: Source = Field(alias="from")
    arch: Arch = Arch.AMD64
    build: dict[StepName, AnyStep] = Field(
        default_factory=dict,
        description="named steps, or none to build just the base. Each plugin runs its steps in document order",
    )

    @field_validator("license")
    @classmethod
    def _spdx(cls, expression: str | None) -> str | None:
        """
        Validate and normalise an SPDX license expression, so `gpl-3.0-or-later` becomes `GPL-3.0-or-later`.
        """
        if expression is None:
            return None
        kind, message = "spdx", "not an SPDX license expression: {reason}"
        try:
            parsed = get_spdx_licensing().parse(expression, validate=True, strict=True)
        except ExpressionError as exc:
            raise PydanticCustomError(kind, message, {"reason": str(exc)}) from exc
        if parsed is None:
            raise PydanticCustomError(kind, message, {"reason": "it's empty"})
        return str(parsed.render())

    @field_validator("keywords")
    @classmethod
    def _words(cls, keywords: list[str]) -> list[str]:
        """
        Lowercase each keyword. Reject an empty one, or one with a comma, which separates them when pushed.
        """
        if any(not keyword.strip() or "," in keyword for keyword in keywords):
            msg = "give each keyword as its own item, without commas"
            raise ValueError(msg)
        return [keyword.lower() for keyword in keywords]

    @field_validator("logo")
    @classmethod
    def _inside(cls, path: PurePosixPath | None) -> PurePosixPath | None:
        """
        Reject a logo outside the manifest's folder.
        """
        if path and (path.is_absolute() or ".." in path.parts):
            msg = "give a path inside the manifest's folder"
            raise ValueError(msg)
        return path

    @model_validator(mode="after")
    def _found(self) -> Self:
        """
        Reject an arch the base isn't built for. `Source` checks the release.
        """
        platforms = self.from_.base.platforms
        if self.arch not in platforms:
            kind, message = "Not-Found", "{distro} for {arch} not found; {distro} has {arches}"
            raise PydanticCustomError(
                kind,
                message,
                {"distro": str(self.from_.distro), "arch": str(self.arch), "arches": ", ".join(sorted(platforms))},
            )
        return self

    @cached_property
    def slug(self) -> str:
        """
        The name as lowercase ASCII letters, digits and hyphens, for file and image names.
        """
        return slugify(self.name)

    def steps_of(self, plugin: PluginName) -> dict[str, Step]:
        """
        Return the steps for `plugin`, in document order.
        """
        return {name: step for name, step in self.build.items() if step.plugin is plugin}

    @classmethod
    def from_yaml(cls, text: str, arch: Arch | None = None) -> Self:
        """
        Parse and validate a manifest, for `arch` if it's given. Raises InvalidManifestError listing every problem.
        """
        try:
            # Every scalar as the text written, so `1.10` stays `1.10` and `yes` stays `yes`
            document = YAML(typ="base").load(text)
        except YAMLError as exc:
            raise InvalidManifestError([_yaml_problem(exc)]) from exc
        if arch and isinstance(document, dict):
            document["arch"] = arch
        try:
            return cls.model_validate(document)
        except ValidationError as exc:
            raise InvalidManifestError(_problems(exc)) from exc


def _yaml_problem(exc: YAMLError) -> Problem:
    """
    Turn a YAML syntax error into a problem, with its line and column when ruamel has them.
    """
    if isinstance(exc, MarkedYAMLError) and exc.problem and exc.problem_mark:
        mark = exc.problem_mark
        return Problem(loc=(), message=f"line {mark.line + 1}, column {mark.column + 1}: {exc.problem}")
    return Problem(loc=(), message=str(exc))


def _problems(exc: ValidationError) -> list[Problem]:
    """
    Convert pydantic errors to problems at YAML paths. pydantic lists plugin tags as enum reprs, so reword that one.
    """
    return [
        Problem(
            loc=_yaml_loc(error["loc"]),
            message=f"plugin {error['ctx']['tag']!r} is not one of {', '.join(PluginName)}"
            if error["type"] == "union_tag_invalid"
            else error["msg"],
        )
        for error in exc.errors()
    ]


def _yaml_loc(loc: Loc) -> Loc:
    """
    Convert a pydantic location to a YAML path, dropping pydantic's labels and a step's plugin tag.
    """
    # Drop labels pydantic adds, such as `[key]` or `function-wrap[wrap_val()]`
    out = [step for step in loc if not (isinstance(step, str) and re.fullmatch(r"[\w-]*\[.*\]", step))]
    match out:
        case ["build", name, str(plugin), *rest] if plugin in PluginName:
            return ("build", name, *rest)
        case _:
            return tuple(out)


__all__ = [
    "AnyStep",
    "AptStep",
    "DnfStep",
    "FlatpakStep",
    "Links",
    "Manifest",
    "PacmanStep",
    "Requirements",
    "SnapStep",
    "Source",
    "Step",
]
