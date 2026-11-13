"""Adapter for an audited *candidate* binding, not release approval."""

from dataclasses import dataclass
import importlib
import math
from typing import Callable

from .model import ModelDescriptor


class BindingUnavailable(RuntimeError):
    pass


FRAME_METHODS = (
    "LoadFromJsonString",
    "LoadParameters", "UpdateMotion", "SaveParameters", "UpdateBlink",
    "UpdateExpression", "UpdateBreath", "UpdatePhysics", "SetParamById", "Draw",
)


def import_binding():
    try:
        module = importlib.import_module("live2d")
    except (ImportError, OSError) as error:
        raise BindingUnavailable("Install the optional native avatar dependencies.") from error
    if getattr(module, "__version__", "") != "1.0.0":
        raise BindingUnavailable("This prototype was audited against live2d-py 1.0.0.")
    missing = [method for method in FRAME_METHODS if not hasattr(module.Model, method)]
    if missing:
        raise BindingUnavailable("The binding lacks required safe loading or fine-grained frame methods.")
    return module


def binding_audit() -> dict:
    module = import_binding()
    return {
        "version": module.__version__,
        "sdk_reported": getattr(module, "__csm_version__", "unknown"),
        "fine_grained_frame_order": True,
        "parameter_limits": all(hasattr(module.Model, m) for m in (
            "GetParamIds", "GetParamMinById", "GetParamMaxById")),
        "drawable_vertices": hasattr(module.Model, "GetDrawableVertices"),
        "expressions_and_motions": True,
        "full_renderer_parity": False,
        "remaining_binding_gaps": [
            "Independent simultaneous idle/action motion managers are not exposed.",
            "Evaluated drawable opacity and dynamic visibility flags are not exposed.",
            "Explicit native renderer framebuffer state is not exposed.",
            "Core evaluation occurs in Draw; no standalone Core.Update is exposed.",
        ],
        "remaining_port_work": [
            "Authored animation controllers, framing, and visible-mesh comparison remain pending.",
        ],
        "sdk_owned_draw_order": True,
        "torso_physics_preparation_available": True,
        "distribution_approval": False,
    }


@dataclass(frozen=True)
class Parameter:
    index: int
    minimum: float
    maximum: float
    default: float


class CubismModel:
    """One model on one current OpenGL context; owned by the Qt GUI thread."""

    def __init__(self, descriptor: ModelDescriptor, module=None):
        if not descriptor.model_json:
            raise BindingUnavailable("Validate the selected model metadata before native loading.")
        self.descriptor = descriptor
        self.module = module or import_binding()
        self.native = self.module.Model()
        # The path loader aborts the process on invalid MOC magic. The public
        # string loader raises ValueError instead, and uses the already-validated
        # immutable snapshot so the metadata file cannot change between reads.
        # Native NormalizeModelHomeDir appends a separator; all relative assets
        # then resolve against this explicit UTF-8 model root, never the cwd.
        self.native.LoadFromJsonString(json_data=descriptor.model_json, create_renderer=True,
                                       root_path=descriptor.path.parent.as_posix())
        if not self.native.IsV3():
            raise BindingUnavailable("Only Cubism 3+ native models are supported here.")
        self.parameters = {
            name: Parameter(index, self.native.GetParamMinByIndex(index),
                            self.native.GetParamMaxByIndex(index),
                            self.native.GetParamDefaultByIndex(index))
            for index, name in enumerate(self.native.GetParamIds())
        }
        self.native.SetAutoBlink(True)
        self.native.SetAutoBreath(True)

    def set_parameter(self, name: str, value: float) -> bool:
        parameter = self.parameters.get(name)
        if parameter is None:
            return False
        if not math.isfinite(value):
            raise ValueError("Parameter values must be finite.")
        self.native.SetParamById(name, min(parameter.maximum, max(parameter.minimum, value)))
        return True

    def advance(self, delta: float, pose: dict[str, float] | None = None,
                before_physics: Callable | None = None):
        """Keep authored offsets after expressions and before physics.

        This deliberately does not use monolithic native.Update(): that would
        evaluate physics before Python gets a chance to compose the pose.
        """
        if not math.isfinite(delta) or delta < 0:
            raise ValueError("Frame delta must be finite and non-negative.")
        delta = min(delta, 0.1)  # suspend/resume cannot feed giant physics steps
        self.native.LoadParameters()
        self.native.UpdateMotion(delta)
        self.native.SaveParameters()
        self.native.UpdateBlink(delta)
        self.native.UpdateExpression(delta)
        self.native.UpdateBreath(delta)
        for name, value in (pose or {}).items():
            self.set_parameter(name, value)
        if before_physics:
            before_physics(self)
        self.native.UpdatePhysics(delta)
        # Native Draw performs Core.Update then renderer.DrawModel. No duplicate
        # Update() is called here: it would overwrite the Python-composed pose.
        self.native.Draw()

    def resize(self, width: int, height: int):
        self.native.Resize(max(1, width), max(1, height))

    def close(self):
        self.native.StopAllMotions()
        self.native.DestroyRenderer()
