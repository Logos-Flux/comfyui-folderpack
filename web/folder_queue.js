// Show the last queue status ("37/136 file.png (n left after this)") in the
// loader node's title after each execution.
import { app } from "../../scripts/app.js";

app.registerExtension({
    name: "FolderQueue.StatusTitle",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "FolderQueueLoadImage") return;
        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            const text = message?.text?.[0];
            if (text) {
                const base = "Load Next From Folder (Queue)";
                this.title = `${base} — ${text}`;
            }
        };
    },
});
