"""Read the complete flow store without changing mitmweb's visible filter."""

import base64
import io
from mitmproxy import command, ctx, flowfilter
from mitmproxy.io import FlowWriter


class CaptureAPI:
    @command.command("workbench.dump")
    def dump(self, expression: str) -> str:
        match = flowfilter.parse(expression)
        output = io.BytesIO()
        writer = FlowWriter(output)
        view = ctx.master.addons.get("view")
        for flow in view.resolve("@all"):
            if match(flow):
                writer.add(flow)
        return base64.b64encode(output.getvalue()).decode("ascii")


addons = [CaptureAPI()]
