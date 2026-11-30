// Show the last queue status ("37/136 file.png (n left after this)") in the
// loader node's title after each execution.
import { app } from "../../scripts/app.js";

const BASE_TITLES = {
    FolderQueueLoadImage: "Load Next Image From Folder (Queue)",
    FolderQueueLoadText: "Load Next Text Prompt From Folder (Queue)",
};

app.registerExtension({
    name: "FolderQueue.StatusTitle",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        const base = BASE_TITLES[nodeData.name];
        if (!base) return;
        const onExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            onExecuted?.apply(this, arguments);
            const text = message?.text?.[0];
            if (text) {
                this.title = `${base} — ${text}`;
            }
        };
    },
});
