# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The plugin interface, and the models plugins return. Only `stages/build/render.py` writes Containerfile syntax.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from typing import ClassVar, Final

from pydantic import BaseModel, ConfigDict, Field

from slipstage.enums import PluginName, Tool
from slipstage.errors import Problem
from slipstage.manifest import Manifest, Step

# Stages every Containerfile has: the base image and the system built on it
BASE: Final = "base"
SYSTEM: Final = "system"


class _Data(BaseModel):
    """
    Base for models built in code. Frozen and rejects unknown fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class Mount(_Data):
    """
    A cache mount if `cache` is set, kept between builds, otherwise an empty tmpfs. Neither ends up in the image.
    """

    target: str
    cache: str | None = Field(default=None, description="cache id, shared by every build that uses it")
    size: str | None = Field(default=None, description="tmpfs size, if more than the default is needed")


class Run(_Data):
    """
    A RUN instruction with its environment and mounts, preceded by a comment saying what it's for.
    """

    what: str = Field(description="what the RUN is for, such as build.<step> or a plugin's own label")
    argv: list[str] = Field(min_length=1)
    shell: bool = Field(
        default=False, description="run argv[0] as a sh -euxo pipefail script, with the rest as its arguments"
    )
    env: dict[str, str] = Field(default_factory=dict, description="variables for its command, set with env(1)")
    mounts: list[Mount] = Field(default_factory=list)

    @property
    def command(self) -> list[str]:
        """
        The full command: argv, run through sh for a script and env(1) when there are variables.
        """
        argv = ["sh", "-euxo", "pipefail", "-c", self.argv[0], "sh", *self.argv[1:]] if self.shell else self.argv
        variables = [f"{name}={value}" for name, value in self.env.items()]
        return ["env", *variables, *argv] if variables else argv


class Copy(_Data):
    """
    A COPY from another stage.
    """

    stage: str
    source: str
    target: str


type Instruction = Run | Copy


class Stage(_Data):
    """
    A build stage, `FROM from_ AS name`, with a comment saying what it makes, followed by its instructions.
    """

    name: str
    from_: str | Tool = Field(description="an earlier stage, or a tools image pulled from the build's registry")
    about: str
    instructions: list[Instruction] = Field(default_factory=list)


def step_loc(name: str) -> tuple[str, str]:
    """
    Return a step's location in the manifest, `build.<name>`.
    """
    return ("build", name)


class Plugin(ABC):
    """
    A plugin handles one kind of step. Each method receives the plugin's steps, of which there is at least one.
    """

    name: ClassVar[PluginName]

    def check(self, manifest: Manifest, steps: Mapping[str, Step]) -> list[Problem]:
        """
        Return every problem with the steps: duplicate packages first, then the plugin's own rules.
        """
        return [*_listed_twice(steps), *self.rules(manifest, steps)]

    async def missing(self, manifest: Manifest, steps: Mapping[str, Step]) -> set[str]:
        """
        Return the packages that can't be had for the manifest's architecture. The build skips them.
        """
        return set()

    def new(self, manifest: Manifest, steps: Mapping[str, Step]) -> Stage | None:
        """
        Return the plugin's own stage, built alongside the system, or None.
        """
        return None

    def init(self, manifest: Manifest, steps: Mapping[str, Step]) -> list[Instruction]:
        """
        Return the instructions that install into the system.
        """
        return []

    def end(self, manifest: Manifest, steps: Mapping[str, Step]) -> list[Instruction]:
        """
        Return the instructions that copy from the plugin's stage. They run after every plugin's `init`, copies last.
        """
        return []

    @abstractmethod
    def rules(self, manifest: Manifest, steps: Mapping[str, Step]) -> Iterator[Problem]:
        """
        Yield problems found by the plugin's own rules.
        """


def _listed_twice(steps: Mapping[str, Step]) -> Iterator[Problem]:
    """
    Yield a problem for each package listed in two steps, ignoring channels and branches.
    """
    listed_by: dict[str, str] = {}
    for name, step in steps.items():
        for package in step.packages:
            # Drop //channel or //branch, so firefox and firefox//edge count as one package
            key = package.partition("//")[0]
            if (other := listed_by.setdefault(key, name)) != name:
                yield Problem(loc=step_loc(name), message=f"{key} is in build.{other} too")
