"""ComfyUI nodes: process every image or text prompt in a folder exactly
once, resuming where you left off, without seed/index bookkeeping.

- FolderQueueLoadImage: claims the next unprocessed image at execution time.
- FolderQueueLoadText: claims the next unprocessed text prompt file.
- FolderQueueSaveImage / SaveText / SaveVideo: save like the core nodes,
  then mark the claim done. A run that fails before a save node leaves
  the file unprocessed.
- FolderQueueStatus: report / reset the per-folder ledger.

Queue as many prompts as you like (e.g. batch count 100); each prompt that
actually runs claims its own next file. Extra queued prompts once the folder
is exhausted stop immediately (configurable).
"""

from __future__ import annotations

import hashlib
import json
import os
import re

import numpy as np
import torch
from PIL import Image, ImageOps, PngImagePlugin

import folder_paths
from comfy.cli_args import args
from comfy.model_management import InterruptProcessingException
from comfy_api.latest import Types

from .ledger import (
    DEFAULT_EXTENSIONS, LEDGER_FILENAME, claim_next, complete_claim, reset,
    status,
)

_SORT_OPTIONS = [
    "name_natural", "name", "modified_oldest", "modified_newest",
    "size_smallest", "size_largest",
]
_LEDGER_LOCATIONS = ["in_folder", "comfy_user_folder"]

# The hidden PROMPT object is a fresh dict per queued prompt and shared by
# every node in that prompt. A strong reference to the last one seen lets us
# tell "another loader in the same prompt" (keep its claim) from "a later
# prompt" (earlier claims are orphans from finished/failed prompts).
_last_prompt = {"obj": None, "token": "startup"}


def _prompt_token(prompt) -> str:
    if prompt is None:
        return "no-prompt"
    if prompt is not _last_prompt["obj"]:
        import uuid
        _last_prompt["obj"] = prompt
        _last_prompt["token"] = uuid.uuid4().hex
    return _last_prompt["token"]


def _resolve_folder(folder: str) -> str:
    if folder and not os.path.isabs(folder) and args.base_directory:
        folder = os.path.join(args.base_directory, folder)
    return os.path.abspath(folder)


def _ledger_path(folder_abs: str, location: str) -> str:
    if location == "comfy_user_folder":
        digest = hashlib.sha1(folder_abs.encode("utf-8")).hexdigest()[:12]
        leaf = os.path.basename(folder_abs.rstrip(os.sep)) or "folder"
        return os.path.join(
            folder_paths.get_user_directory(), "folder-queue",
            f"{leaf}-{digest}.json")
    return os.path.join(folder_abs, LEDGER_FILENAME)


def _parse_extensions(value, default=DEFAULT_EXTENSIONS) -> tuple:
    """Normalize a user extension list like ".txt, md; json" to a tuple."""
    if value is None or not str(value).strip():
        return tuple(default)
    extensions = []
    for token in re.split(r"[,\s;]+", str(value).strip()):
        if not token:
            continue
        ext = token.lower() if token.startswith(".") else f".{token.lower()}"
        if not re.fullmatch(r"\.[a-z0-9]+", ext):
            raise ValueError(
                f"Unsupported file extension {token!r}; use values like "
                f"'.txt,.md'.")
        if ext not in extensions:
            extensions.append(ext)
    if not extensions:
        raise ValueError("At least one file extension is required.")
    return tuple(extensions)


def _claim_next_or_stop(folder, ledger_location, prompt,
                        include_subfolders, sort, on_exhausted,
                        claim_timeout_minutes=240,
                        extensions=DEFAULT_EXTENSIONS):
    """Resolve a folder, claim its next pending file, and handle exhaustion."""
    folder_abs = _resolve_folder(folder)
    if not os.path.isdir(folder_abs):
        raise FileNotFoundError(f"Folder '{folder_abs}' cannot be found.")
    ledger_path = _ledger_path(folder_abs, ledger_location)

    claim = claim_next(
        folder_abs, ledger_path, _prompt_token(prompt),
        include_subfolders=include_subfolders, extensions=extensions,
        sort=sort, claim_timeout_sec=claim_timeout_minutes * 60)

    if claim is None:
        st = status(folder_abs, ledger_path,
                    include_subfolders=include_subfolders,
                    extensions=extensions, sort=sort)
        msg = (f"Folder queue exhausted: {len(st['completed'])}/"
               f"{st['total']} processed in '{folder_abs}'. "
               f"Ledger: {ledger_path}")
        print(f"[FolderQueue] {msg}")
        if on_exhausted == "stop_prompt":
            raise InterruptProcessingException()
        raise RuntimeError(msg)
    return claim, ledger_path


def _output_prefix(filename_prefix: str, filename) -> str:
    prefix = filename_prefix.strip().rstrip("/")
    if filename:
        prefix = f"{prefix}/{filename}" if prefix else filename
    return prefix


def _completion_status(claim_id, ledger_path, saved_rel: str) -> str:
    """Status suffix after a successful save. Marks the claim done when
    both halves of the claim are wired; warns loudly when only one is,
    because progress then silently stalls on the same file."""
    if claim_id and ledger_path:
        record = complete_claim(ledger_path, claim_id, output=saved_rel)
        if record:
            return f" — marked done: {record['relpath']}"
        return " — claim not found (already completed?)"
    if claim_id or ledger_path:
        missing = "ledger_path" if claim_id else "claim_id"
        return (f" — WARNING: {missing} not connected, file NOT marked "
                f"done and will be loaded again next run")
    return ""


def _resize(img: Image.Image, width: int, height: int, mode: str) -> Image.Image:
    if width <= 0 or height <= 0 or img.size == (width, height) or mode == "none":
        return img
    if mode == "stretch":
        return img.resize((width, height), Image.Resampling.LANCZOS)
    iw, ih = img.size
    if mode == "crop":
        scale = max(width / iw, height / ih)
        resized = img.resize(
            (round(iw * scale), round(ih * scale)), Image.Resampling.LANCZOS)
        left = (resized.size[0] - width) // 2
        top = (resized.size[1] - height) // 2
        return resized.crop((left, top, left + width, top + height))
    # pad
    scale = min(width / iw, height / ih)
    resized = img.resize(
        (round(iw * scale), round(ih * scale)), Image.Resampling.LANCZOS)
    out = Image.new("RGB", (width, height), (0, 0, 0))
    out.paste(resized, ((width - resized.size[0]) // 2,
                        (height - resized.size[1]) // 2))
    return out


class FolderQueueLoadImage:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folder": ("STRING", {"default": "input",
                    "tooltip": "Folder of images, relative to the ComfyUI folder or absolute."}),
                "sort": (_SORT_OPTIONS,),
                "include_subfolders": ("BOOLEAN", {"default": False}),
                "ledger_location": (_LEDGER_LOCATIONS,),
                "on_exhausted": (["stop_prompt", "error"],),
            },
            "optional": {
                "width": ("INT", {"default": 0, "min": 0, "step": 1,
                    "tooltip": "0 = keep original size."}),
                "height": ("INT", {"default": 0, "min": 0, "step": 1}),
                "keep_aspect_ratio": (["none", "crop", "pad", "stretch"],),
                "claim_timeout_minutes": ("INT", {"default": 240, "min": 1, "step": 1}),
            },
            "hidden": {"prompt": "PROMPT"},
        }

    RETURN_TYPES = ("IMAGE", "MASK", "STRING", "STRING", "STRING",
                    "STRING", "STRING", "STRING", "INT", "INT", "INT")
    RETURN_NAMES = ("image", "mask", "filename", "filename_no_ext",
                    "file_path", "claim_id", "ledger_path", "status",
                    "index", "total", "remaining_after")
    FUNCTION = "load_next"
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Loads the next not-yet-processed image from a folder. "
                   "Pair with a Folder Queue save node, which marks it done.")
    SEARCH_ALIASES = ["folder queue image loader", "load next image",
                      "batch folder resume"]

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")  # a claim must never come from the cache

    def load_next(self, folder, sort, include_subfolders, ledger_location,
                  on_exhausted, width=0, height=0, keep_aspect_ratio="none",
                  claim_timeout_minutes=240, prompt=None):
        claim, ledger_path = _claim_next_or_stop(
            folder, ledger_location, prompt, include_subfolders, sort,
            on_exhausted, claim_timeout_minutes)

        entry = claim.entry
        img = ImageOps.exif_transpose(Image.open(entry.abspath))
        img = _resize(img, width, height, keep_aspect_ratio)
        w, h = img.size

        if "A" in img.getbands():
            mask_np = np.array(img.getchannel("A")).astype(np.float32) / 255.0
            mask = 1.0 - torch.from_numpy(mask_np)
        else:
            mask = torch.zeros((h, w), dtype=torch.float32)
        image_np = np.array(img.convert("RGB")).astype(np.float32) / 255.0
        image = torch.from_numpy(image_np)[None,]

        status_text = (f"{claim.index + 1}/{claim.total} {entry.relpath} "
                       f"({claim.remaining_after} left after this)")
        print(f"[FolderQueue] {status_text}")
        result = (image, mask, entry.filename, entry.stem, entry.abspath,
                  claim.claim_id, ledger_path, status_text,
                  claim.index + 1, claim.total, claim.remaining_after)
        return {"ui": {"text": [status_text]}, "result": result}


class FolderQueueLoadText:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folder": ("STRING", {"default": "input/prompts",
                    "tooltip": "Folder of text prompt files, relative to the ComfyUI folder or absolute."}),
                "sort": (_SORT_OPTIONS,),
                "include_subfolders": ("BOOLEAN", {"default": False}),
                "ledger_location": (_LEDGER_LOCATIONS,),
                "on_exhausted": (["stop_prompt", "error"],),
            },
            "optional": {
                "extensions": ("STRING", {"default": ".txt,.md",
                    "tooltip": "Comma-separated prompt file extensions, e.g. .txt,.md,.json."}),
                "claim_timeout_minutes": ("INT", {"default": 240, "min": 1, "step": 1}),
            },
            "hidden": {"prompt": "PROMPT"},
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "STRING",
                    "STRING", "STRING", "INT", "INT", "INT")
    RETURN_NAMES = ("text", "filename", "filename_no_ext", "file_path",
                    "claim_id", "ledger_path", "status", "index", "total",
                    "remaining_after")
    FUNCTION = "load_next"
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Loads the text from the next not-yet-processed prompt "
                   "file in a folder. Pair with a Folder Queue save node, "
                   "which marks the prompt done after a successful run.")
    SEARCH_ALIASES = ["folder queue text loader", "load next prompt",
                      "text prompt queue", "batch prompts resume"]

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")  # a claim must never come from the cache

    def load_next(self, folder, sort, include_subfolders, ledger_location,
                  on_exhausted, extensions=".txt,.md",
                  claim_timeout_minutes=240, prompt=None):
        claim, ledger_path = _claim_next_or_stop(
            folder, ledger_location, prompt, include_subfolders, sort,
            on_exhausted, claim_timeout_minutes,
            extensions=_parse_extensions(extensions, (".txt", ".md")))

        entry = claim.entry
        with open(entry.abspath, "r", encoding="utf-8-sig",
                  errors="replace") as f:
            text = f.read()

        status_text = (f"{claim.index + 1}/{claim.total} {entry.relpath} "
                       f"({claim.remaining_after} left after this)")
        print(f"[FolderQueue] {status_text}")
        result = (text, entry.filename, entry.stem, entry.abspath,
                  claim.claim_id, ledger_path, status_text,
                  claim.index + 1, claim.total, claim.remaining_after)
        return {"ui": {"text": [status_text]}, "result": result}


class FolderQueueSaveImage:
    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"
        self.compress_level = 4

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "filename_prefix": ("STRING", {"default": "folder-queue",
                    "tooltip": "Output subfolder/prefix. The source filename (when connected) is appended."}),
            },
            "optional": {
                "filename": ("STRING", {"forceInput": True,
                    "tooltip": "Connect the loader's filename_no_ext to keep source names."}),
                "claim_id": ("STRING", {"forceInput": True}),
                "ledger_path": ("STRING", {"forceInput": True}),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    RETURN_TYPES = ("IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("images", "saved_path", "status")
    FUNCTION = "save_and_complete"
    OUTPUT_NODE = True
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Save Image that also marks the loader's claimed file as "
                   "processed in the folder ledger.")
    SEARCH_ALIASES = ["folder queue save", "save and mark done"]

    def save_and_complete(self, images, filename_prefix="folder-queue",
                            filename=None, claim_id=None, ledger_path=None,
                            prompt=None, extra_pnginfo=None):
        prefix = _output_prefix(filename_prefix, filename)

        full_folder, fname, counter, subfolder, _ = \
            folder_paths.get_save_image_path(
                prefix, self.output_dir, images[0].shape[1], images[0].shape[0])

        results, saved_rel = [], []
        for batch_number, image in enumerate(images):
            arr = 255.0 * image.cpu().numpy()
            img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
            metadata = None
            if not args.disable_metadata:
                metadata = PngImagePlugin.PngInfo()
                if prompt is not None:
                    metadata.add_text("prompt", json.dumps(prompt))
                if extra_pnginfo is not None:
                    for key in extra_pnginfo:
                        metadata.add_text(key, json.dumps(extra_pnginfo[key]))
            file = f"{fname.replace('%batch_num%', str(batch_number))}_{counter:05}_.png"
            img.save(os.path.join(full_folder, file), pnginfo=metadata,
                     compress_level=self.compress_level)
            results.append({"filename": file, "subfolder": subfolder,
                            "type": self.type})
            saved_rel.append(os.path.join(subfolder, file) if subfolder else file)
            counter += 1

        status_text = f"Saved {', '.join(saved_rel)}"
        status_text += _completion_status(claim_id, ledger_path, saved_rel[0])
        print(f"[FolderQueue] {status_text}")
        return {"ui": {"images": results, "text": [status_text]},
                "result": (images, saved_rel[0], status_text)}


class FolderQueueSaveText:
    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "text": ("STRING", {"forceInput": True}),
                "filename_prefix": ("STRING", {"default": "folder-queue",
                    "tooltip": "Output subfolder/prefix. The source filename (when connected) is appended."}),
                "format": (["txt", "md", "json", "csv"],),
            },
            "optional": {
                "filename": ("STRING", {"forceInput": True,
                    "tooltip": "Connect the loader's filename_no_ext to name the text file after its source image."}),
                "claim_id": ("STRING", {"forceInput": True}),
                "ledger_path": ("STRING", {"forceInput": True}),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("text", "saved_path", "status")
    FUNCTION = "save_and_complete"
    OUTPUT_NODE = True
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Save Text that also marks the loader's claimed file as "
                   "processed in the folder ledger.")
    SEARCH_ALIASES = ["folder queue save text", "save text and mark done"]

    def save_and_complete(self, text, filename_prefix="folder-queue",
                            format="txt", filename=None, claim_id=None,
                            ledger_path=None):
        prefix = _output_prefix(filename_prefix, filename)
        full_folder, fname, counter, subfolder, _ = \
            folder_paths.get_save_image_path(prefix, self.output_dir, 1, 1)

        file = f"{fname}_{counter:05}.{format}"
        filepath = os.path.join(full_folder, file)

        if format == "json":
            try:
                text = json.dumps(json.loads(text), indent=2,
                                  ensure_ascii=False)
            except ValueError:
                pass  # not JSON: save as given, like core Save Text

        tmp = f"{filepath}.tmp-{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, filepath)

        saved_rel = os.path.join(subfolder, file) if subfolder else file
        status_text = f"Saved {saved_rel}"
        status_text += _completion_status(claim_id, ledger_path, saved_rel)
        print(f"[FolderQueue] {status_text}")
        return {"ui": {"text": [status_text]},
                "result": (text, saved_rel, status_text)}


class FolderQueueSaveVideo:
    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "video": ("VIDEO",),
                "filename_prefix": ("STRING", {"default": "folder-queue",
                    "tooltip": "Output subfolder/prefix. The source filename (when connected) is appended."}),
                "format": (["auto", "mp4", "mkv", "webm", "mov"],),
                "codec": (["auto", "h264", "av1", "prores"],),
            },
            "optional": {
                "filename": ("STRING", {"forceInput": True,
                    "tooltip": "Connect the loader's filename_no_ext to name the video after its source image."}),
                "claim_id": ("STRING", {"forceInput": True}),
                "ledger_path": ("STRING", {"forceInput": True}),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    RETURN_TYPES = ("VIDEO", "STRING", "STRING")
    RETURN_NAMES = ("video", "saved_path", "status")
    FUNCTION = "save_and_complete"
    OUTPUT_NODE = True
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Save Video that also marks the loader's claimed file as "
                   "processed in the folder ledger.")
    SEARCH_ALIASES = ["folder queue save video", "save video and mark done"]

    def save_and_complete(self, video, filename_prefix="folder-queue",
                            format="auto", codec="auto", filename=None,
                            claim_id=None, ledger_path=None, prompt=None,
                            extra_pnginfo=None):
        if format == "auto":
            format = {"av1": "webm", "prores": "mov"}.get(codec, "mp4")
        if codec == "auto":
            codec = {"mov": "prores", "webm": "av1"}.get(format, "auto")

        prefix = _output_prefix(filename_prefix, filename)
        width, height = video.get_dimensions()
        full_folder, fname, counter, subfolder, _ = \
            folder_paths.get_save_image_path(
                prefix, self.output_dir, width, height)

        metadata = None
        if not args.disable_metadata:
            saved_metadata = {}
            if extra_pnginfo is not None:
                saved_metadata.update(extra_pnginfo)
            if prompt is not None:
                saved_metadata["prompt"] = prompt
            if saved_metadata:
                metadata = saved_metadata

        ext = Types.VideoContainer.get_extension(format)
        file = f"{fname}_{counter:05}_.{ext}"
        video.save_to(
            os.path.join(full_folder, file),
            format=Types.VideoContainer(format),
            codec=Types.VideoCodec(codec),
            metadata=metadata,
        )

        saved_rel = os.path.join(subfolder, file) if subfolder else file
        status_text = f"Saved {saved_rel}"
        status_text += _completion_status(claim_id, ledger_path, saved_rel)
        print(f"[FolderQueue] {status_text}")
        results = [{"filename": file, "subfolder": subfolder,
                    "type": self.type, "format": f"video/{ext}",
                    "fullpath": os.path.join(full_folder, file),
                    "animated": True}]
        return {"ui": {"images": results, "text": [status_text]},
                "result": (video, saved_rel, status_text)}


class FolderQueueStatus:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folder": ("STRING", {"default": "input"}),
                "sort": (_SORT_OPTIONS,),
                "include_subfolders": ("BOOLEAN", {"default": False}),
                "ledger_location": (_LEDGER_LOCATIONS,),
                "action": (["status_only", "clear_claims",
                            "clear_completed", "clear_all"],),
            },
            "optional": {
                "extensions": ("STRING", {"default": "",
                    "tooltip": "Blank counts image files. For a text prompt folder, match the loader, e.g. .txt,.md."}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("report",)
    FUNCTION = "report"
    OUTPUT_NODE = True
    CATEGORY = "FolderQueue"
    DESCRIPTION = ("Reports folder-queue progress, and can clear completed "
                   "entries (reprocess) or stale claims.")

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")

    def report(self, folder, sort, include_subfolders, ledger_location,
               action, extensions=""):
        folder_abs = _resolve_folder(folder)
        if not os.path.isdir(folder_abs):
            raise FileNotFoundError(f"Folder '{folder_abs}' cannot be found.")
        ledger_path = _ledger_path(folder_abs, ledger_location)

        notes = ""
        if action != "status_only":
            removed = reset(
                ledger_path,
                clear_completed=action in ("clear_completed", "clear_all"),
                clear_claims=action in ("clear_claims", "clear_all"))
            notes = (f"Cleared {removed['completed']} completed, "
                     f"{removed['claims']} claims.\n")

        st = status(folder_abs, ledger_path,
                    include_subfolders=include_subfolders,
                    extensions=_parse_extensions(extensions), sort=sort)
        report = (
            f"{notes}Folder: {folder_abs}\nLedger: {ledger_path}\n"
            f"Processed {len(st['completed'])}/{st['total']}, "
            f"claimed {len(st['claimed'])}, pending {len(st['pending'])}\n"
            f"Next: {st['next'] or '(none — folder exhausted)'}"
        )
        print(f"[FolderQueue]\n{report}")
        return {"ui": {"text": [report]}, "result": (report,)}


NODE_CLASS_MAPPINGS = {
    "FolderQueueLoadImage": FolderQueueLoadImage,
    "FolderQueueLoadText": FolderQueueLoadText,
    "FolderQueueSaveImage": FolderQueueSaveImage,
    "FolderQueueSaveText": FolderQueueSaveText,
    "FolderQueueSaveVideo": FolderQueueSaveVideo,
    "FolderQueueStatus": FolderQueueStatus,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "FolderQueueLoadImage": "Load Next Image From Folder (Queue)",
    "FolderQueueLoadText": "Load Next Text Prompt From Folder (Queue)",
    "FolderQueueSaveImage": "Save Image (Folder Queue)",
    "FolderQueueSaveText": "Save Text (Folder Queue)",
    "FolderQueueSaveVideo": "Save Video (Folder Queue)",
    "FolderQueueStatus": "Folder Queue Status / Reset",
}
