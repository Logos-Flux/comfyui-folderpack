# FolderPack workflow examples

Start with [`FolderPack_Minimal_Example.json`](FolderPack_Minimal_Example.json).
It has no model or third-party node dependencies: its enabled image lane
copies the next claimed image to the output folder, while its bypassed text
lane copies the next claimed prompt. Put your own graph between a loader
and its saver to make it useful.

[`FolderPack_Workflow_Example.json`](FolderPack_Workflow_Example.json) is a
showcase canvas with six independent Folder Queue sections:

| Section | Loader | Processing | Saver that marks it done |
|---|---|---|---|
| Text to Text | Text Prompt | Prompt Enhance subgraph | Save Text |
| Text to Video | Text Prompt | MiniMax H3 (Pika Flex) subgraph | Save Video |
| Text to Image | Text Prompt | Krea 2 subgraph | Save Image |
| Image to Video | Image | MiniMax H3 (Pika Flex) subgraph | Save Video |
| Image to Image | Image | Krea 2 Image Edit subgraph | Save Image |
| Image to Text | Image | QwenVL (Ollama) captioning | Save Text |

## Running it

Every section ships **bypassed**. Enable exactly one section at a time:
select its loader, processing subgraph/node, and saver, and set them back
to Always. If several sections are enabled in one queued prompt, each
loader claims a *different* next file and every enabled branch runs.

Before queueing, point the section's loader `folder` at your files. The
defaults are `input` for image sections and `input/prompts` (`.txt,.md`)
for text prompt sections. Outputs keep the source name via the saver's
`filename` input (wired from `filename_no_ext`) under the `folder-queue/`
output prefix. Queue as many copies of the prompt as files you want to
process; extra prompts stop cleanly when the folder is exhausted.

The long default prompt texts inside the processing subgraphs were
replaced with a placeholder for publication — put your own prompt back
inside the subgraph you enable.

## Requirements beyond ComfyUI core

The Folder Queue nodes themselves need nothing extra. The showcase
processing subgraphs do:

- Node packs: `ComfyUI-QwenVL` (`QwenVL (Ollama)`, Image to Text),
  `comfyui-krea2-ostris-edit`, and `Krea-2-Two-Stage-Sampler`
  (Krea sections). Everything else is ComfyUI core / comfy_extras.
- An Ollama service with the `qwen3-vl:4b` model for Image to Text.
- Models referenced by the subgraphs, notably the MiniMax H3 set
  (`minimax_h3_fl2va_pruned_int8_convrot`, `qwen3vl_32b_minimax_h3_nvfp4_awq`,
  the H3 video/audio VAEs, `pika_h3_flex_fl2va_v1_bf16` LoRA), the Krea 2
  set (`krea2_turbo`, `qwen3vl_4b_*`, `qwen_image_vae`, the WorldMorph
  LoRA), and `Qwen3-VL-4B-Instruct-Uncensored-bf16` for Prompt Enhance.
  Swap in your own checkpoints if you don't use these.

If you only want FolderPack's queue mechanics, any single section is the
whole pattern: loader → your graph → matching Folder Queue saver, with
`filename_no_ext`, `claim_id`, and `ledger_path` wired loader → saver.
