# Slide Image Processor 1.0.5

A Fiji plugin that turns whole-slide scans of tissue sections into one
cropped, numbered, correctly oriented image per section.

It runs in three steps, all started from one launcher:

| Step | Tool | What it does |
|---|---|---|
| 1 | Exposure & rotation | Builds an image pyramid for fast viewing, sets the display range and pseudo-color of each channel, rotates / flips whole slides. Image export is optional. |
| 2 | Section Cropper | Detects the sections on every slide, lets you edit them (draw, wand, split, merge, delete, reorder, sample names) and exports one file per section. |
| 3 | Section Orienter | Flip / rotate / move / erase tags per section, sample by sample, section order, then writes the re-oriented series (optionally as pyramidal OME-TIFF). |

## Requirements

- Fiji. Jython and Bio-Formats come with it; nothing else is needed.
- Tested with Fiji on Windows 11 (ImageJ 1.54p, Java 8, Jython 2.7.4). macOS and Linux have not been tested.
- Enough free disk space next to the images for the pyramid (folder `.misp_workspace`).

## Installation

1. Close Fiji.
2. Unzip this archive. It contains this README and a `sjleen` folder.
3. Copy the `sjleen` folder into the `plugins` folder of Fiji:
   - Windows / Linux: `Fiji.app/plugins/`
   - macOS: right-click `Fiji.app` > **Show Package Contents**, then `plugins/`

   Writing there needs permission to change the Fiji folder (for example, Fiji under `C:\Program Files` needs an administrator).
4. Start Fiji and run **Plugins > sjleen > Slide Image Processor v1.0.5**.

Only the launcher (`Slide_Image_Processor_v1.0.5.py`) appears in the menu; the three tools open from it.

## Updating

1. Close Fiji.
2. In `plugins/sjleen/`, delete:
   - the folder `Slide_Image_Processor_lib` (it holds compiled `$py.class` files that could keep running the old code)
   - the old launcher `Slide_Image_Processor_v<old>.py` (otherwise both versions appear in the menu)
3. Copy the new `sjleen` folder in as above and start Fiji.

Other files you keep in `plugins/sjleen/` are not touched. Projects and their pyramids are kept.

## Quick start

1. In the launcher, choose the folder that holds the slide images. Sub-folders are included.
2. **Step 1:** check the images, set the exposure of each channel, rotate slides if needed, then **Save to project**.
3. **Step 2:** **Detect selected slides**, fix the sections, set sample names, **Save to project**, then **Files > Export files...**.
4. **Step 3:** go through the samples, flip / rotate where needed, **Validate sample**, then **Files > Export files...**.

**Open** (right of **Browse...**) opens the chosen folder in Explorer / Finder. The folder field undoes with Ctrl+Z (redo Ctrl+Y or Ctrl+Shift+Z).

Under each launcher button, a status list shows what that step has produced: green = done, red = needed for the next step, gray = optional or not done yet.

**Reset...** next to each launcher button clears that step's work and that of every later step (step 1: exposure, rotation and image list; step 2: sections, sample names and detection settings; step 3: flip / rotation / move tags). Close the step windows first. Exported image files and the pyramid are kept, and the project before the reset is kept in `.section_pipeline/history`.

## File names

The channel is read from the file names, for example `01_DAPI_1-6x16.tif` and `01_647_1-6x16.tif` form one slide with two channels. Name pieces are separated by `_` (each one, so `__` holds an empty piece) or spaces; `-` stays inside a piece. Files that hold several channels (multi-channel TIFF, RGB) are split into their channels automatically. The same file name may appear in different sub-folders.

## Outputs

All results stay inside the project folder.

```
<project>/
  .section_pipeline/project.json      all settings, sections and tags (the project)
  .misp_workspace/                    image pyramid (can be deleted; rebuilt by step 1)
  sections_<date>/                    step 2 export
    merged_8bit_color_JPG/<sub-folder>/001_<sample>_<slide>_Merge.jpg
    merged_orig_color_TIF/<sub-folder>/...   one hyperstack TIF per section (Analysis preset)
    ROIs/<sub-folder>/<slide>_sections.zip   (optional) ImageJ ROI set per slide
    sections.csv, jobs.csv, SectionCropper__..._export parameters.md
  oriented_sections_<date>/           step 3 export (same layout)
```

- Every export writes a `..._export parameters.md` with all the settings used.
- **Ignore subfolders** (step 1 and step 2 export) puts all files of a type in one folder instead of following the source sub-folders.
- Step 3 export size: by default each image is flipped / rotated in its own bounding box (moves are not used). **Same size for all images** puts every image on one shared box, placed by its move, so the series stays aligned as on screen.
- In step 3, unchecking **Write all files to a new folder** renames the step-2 folder to `oriented_<name>` and rewrites only the turned images in place.
- JPG quality is 95, TIF is uncompressed. In step 3, JPGs are re-oriented from their TIF twin when one exists, so they are compressed only once.
- `merged_orig_color` TIF keeps every channel (raw values, LUT, display range) as one hyperstack per section; `merged_8bit_gray` is the same with the exposure applied (8-bit, gray LUTs); `merged_8bit_color` is an RGB picture. The step 2 **Analysis** preset writes `merged_orig_color` TIF.
- Step 2 **Tight crop** cuts each section to its own outline (no padding) and fills outside it with the fill value.
- TIFs carry the pixel size: the project setting, else the slide's own image metadata.
- Step 3 **Save as pyramidal OME-TIFF** (new folder only) writes TIFs as `.ome.tif` with a resolution pyramid (512 px tiles, lossless zlib) for ABBA / QuPath. JPG / PNG are written as before.
- Step 3 exports several sections at once (**Speed**: automatic from cores and free memory, or a fixed number). After the export every file is checked (present, not empty, readable header); problems are listed with the errors.
- **ROI sets** (step 2 export option): each slide's section outlines as an ImageJ ROI set (`.zip`, open with the ROI Manager), named `NNN_sample`, in the pixel coordinates of the original slide image. With no image output ticked, only the ROI sets are written (a few seconds).

## Notes

- **Pixel size.** Detection lengths are in µm by default. The pixel size is read from the image files (TIFF calibration / OME metadata). If the files carry none, step 2 asks for it (Detection > pixel size), or switch the lengths to px.
- **Skip building and using L1** (launcher, on by default) makes the pyramid build much faster and smaller, at a small cost when viewing at mid zoom.
- **Sample names changed after an export?** Use step 2 **Files > Update names...**. It renames the exported files (step 2 and step 3) without cropping again. The launcher warns when names are out of date.
- **Touching sections.** Step 2 cuts sections that touch at a narrow neck (Touching > depth) and splits blobs much larger than a typical section (Touching > size x). Anything still merged can be split with the **Split** tool.
- **Step 3 keys.** Default shortcuts include Q / E (rotate 1 degree counter-clockwise / clockwise) and W / A / S / D (move up / left / down / right by 0.2% of the image size, with Shift 1%); change any of them with **Keys...**.
- **Mac.** Shortcuts written with Ctrl here use Cmd on a Mac (Cmd+Z, Cmd+S, Cmd+A, Cmd+click ...).
- **Step 3 tools.** **Snap point selection**: *Vertical orient* / *Horizontal orient* turn the image so that two clicked points are one above the other / side by side (vertical: that line becomes the center line); *Select top placement* turns the clicked point to the top. **Eraser** paints areas to be filled with the fill value on export (the section files are not changed; `[` / `]` brush size, Esc off); an image in its own box is then cropped to what is left. **Order** (Earlier / Later) moves a section within its sample; the export renames its files to the new number (new folder only). **Show preview** draws the current section as the export would write it.
- **Step 3 guides.** **Grid** and **Center lines** show a grid and a cross whose center is the 0 point. Drag the horizontal line to set its height (double-click it to put it back at the image center). Rotation turns the image about the 0 point; **Flip** mirrors the image as shown about the vertical line, so a midline aligned by rotation stays aligned.

## Version

- **1.0.5** (2026-12-09) - step 2 / step 3 features contributed by Amir Alayoubi
  - Step 2: **Analysis** preset writes one hyperstack TIF per section (`merged_orig_color`); new `merged_8bit_gray` hyperstack output; **Tight crop** option; pixel size from the slide's metadata when the project has none.
  - Step 3: **Snap point selection** (vertical / horizontal orient, top placement), **Eraser**, section **Order** buttons, **Show preview**, **Save as pyramidal OME-TIFF**, several sections exported at once.
  - Step 3: every exported file is checked after the export; a race that could leave a file unwritten when several sections created the same folder at once is fixed.
  - Step 3: the info line keeps a fixed height (the image no longer flickers while moving it on a Mac).
  - Step 2 **Update names** also renames step 3 `.ome.tif` files.

- **1.0.4** (2026-11-19)
  - Launcher: **Reset...** button per step; resetting a step also resets the later steps.
  - Launcher: **Open** button for the chosen folder; undo / redo in the folder field.
  - Mac: shortcuts use Cmd instead of Ctrl in every tool.
  - Step 2: a polygon finished with a double-click no longer keeps a duplicate point; sections without area are refused, and dropped when a project is opened (such a section made step 2 fail on every start).
  - Step 3: 1-degree rotation moved to Q / E; W / A / S / D move the image (Shift: larger steps).
  - Step 3: **Grid** and **Center lines**, with a draggable horizontal line; rotation turns about the 0 point; **Flip** mirrors the image as shown; fine rotation no longer changes the zoom.
  - Step 3 export: **Same size for all images** option (one shared box, moves kept); by default each image keeps its own bounding box.

- **1.0.3** (2026-11-10)
  - Step 2 export: each slide is read once and its sections are cut in memory (when the slide fits in half the free memory and the exported sections cover at least a quarter of it), instead of reading every section and channel from the file. Output is pixel-identical; exports are faster, most of all for compressed TIFFs.
- **1.0.2** (2026-11-04)
  - File names: every `_` separates pieces, so `__` counts as an empty piece, and `-` no longer splits (`s1-2`, `1-4x4` stay one piece). Folders that mix such names now load. Slide IDs of existing projects are unchanged.
- **1.0.1** (2026-10-20)
  - Step 1: the level (min / max) setting now applies to 8-bit images, in the viewer and in 8-bit / merged exports.
  - Step 1: channel detection from the file names no longer guesses when the name pattern allows several readings (for example 3 slides x 4 channels): channel-like names (DAPI, GFP, Cy5, 488, C1 ...) decide, otherwise you are asked.
  - Step 1: Apply / Auto / Export buttons respond to every click (trackpads).
  - Step 2: ROI sets export option.
  - Step 3: 1-degree rotation shortcuts (A / S by default).
- **1.0.0** (2026-10-12): first release.
