import attr

from ..factory import target_factory
from ..step import step
from ..util.managedfile import ManagedFile
from .common import Driver

from ..util.helper import processwrapper


@target_factory.reg_driver
@attr.s(eq=False)
class FlashScriptDriver(Driver):
    bindings = {
        "device": {
            "USBFlashableDevice",
            "NetworkUSBFlashableDevice",
        },
    }
    script = attr.ib(
        default=None,
        validator=attr.validators.optional(attr.validators.instance_of(str)),
    )
    tool = attr.ib(
        default=None,
        validator=attr.validators.optional(attr.validators.instance_of(str)),
    )
    args = attr.ib(
        default=attr.Factory(list),
        validator=attr.validators.optional(attr.validators.instance_of(list)),
    )

    def __attrs_post_init__(self):
        super().__attrs_post_init__()
        if self.script is not None and self.tool is not None:
            raise ValueError("script and tool are mutually exclusive")
        if self.tool is not None and self.target.env:
            self.tool = self.target.env.config.get_tool(self.tool)

    def on_activate(self):
        pass

    def on_deactivate(self):
        pass

    @Driver.check_active
    @step(args=["script"])
    def flash(self, script=None, args=None, timeout=None):
        """
        Runs the flashing program on the host of the bound device.

        Without a script, the configured tool is run as-is, nothing is
        transferred. Otherwise the script is transferred first.

        Args:
            script (str): optional, path to the script to write to bound Flashable Device
        """
        if script is None and self.tool is None and self.script is not None:
            script = self.target.env.config.get_image_path(self.script)
        assert script or self.tool, "flash requires a script or a tool"

        if args is None:
            args = self.args

        if script:
            mf = ManagedFile(script, self.device)
            mf.sync_to_resource()
            cmd = [mf.get_remote_path()] + [a.format(device=self.device, file=mf) for a in args]
        else:
            cmd = [self.tool] + [a.format(device=self.device) for a in args]

        self.logger.debug("Running command '%s'", " ".join(cmd))
        processwrapper.check_wrapped_output(
            self.device, cmd, print_on_silent_log=True, timeout=timeout
        )
