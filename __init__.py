"""FolderPack: process every image in a folder exactly once.

The Folder Queue nodes as a standalone ComfyUI node pack. Node class names
(FolderQueue*) are the saved-workflow contract and stay stable across
releases.
"""

from .nodes.folder_queue import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS

WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
