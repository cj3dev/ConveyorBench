"""ConveyorBench engine, scenarios, SDK and developer kit."""

__version__ = "0.1.0.dev0"
RULES_VERSION = "0.1.0"
TASK = "sorthub"
TASK_VERSION = "0.1.0"
PROTOCOL = "cb-ctrl/0.1"
REPLAY_FORMAT = "cbr/0.2"  # 0.2 sealed the footer (canon.footer_seal); fbr/0.1 files are refused
OLDER_REPLAY_FORMATS = ("fbr/0.1",)
SCENARIO_FORMAT = "fb-scenario/0.1"


def run(controller_cls, scenario_path):
    """Run a controller class in-process for unsafe debugging, without limits."""
    from .engine import Engine, load_scenario
    from .rng import derive_controller_seed
    from .runner.local import DEV_CONTROLLER_SECRET, run_debug_controller

    scenario = load_scenario(scenario_path)
    engine = Engine(scenario, controller_seed=derive_controller_seed(DEV_CONTROLLER_SECRET, scenario.sha256))
    return run_debug_controller(engine, controller_cls)
