# SmartSort V1.5.1 — user manual, upgrade guide, and technical notes

**Release:** 1.5.1  
**Source files:** `app.py` and `engine.py`  
**Purpose:** Organize a personal photo library locally, recognize enrolled people, discover related photos, and help you name useful albums.  
**Release format:** Python source. This download does not include an executable, a Python environment, or model weights.

V1.5.1 builds on the working V1.5 application. It adds a more flexible People workflow, album management, adjustable navigation, AVIF support, and explicit preparation for offline use. Existing semantic clustering, captions, duplicate review, photo renaming, search, favorites, and metadata backups remain available.

## 1. What changed

| Area | V1.5.1 behavior |
|---|---|
| Add a person | Start with **2 different approved reference photographs**, with up to 24 references per person. You choose the correct face in each reference. |
| People in discoveries | Discoveries can show cached evidence that faces are present. Review selected photos and create a person or add them to an existing person's album. |
| Existing People tags | The new discovery action **adds** the selected person while preserving other people already tagged in those photos. |
| People and scene albums | New scans can recognize a person and also put the photo in an ordinary scene album. A person is an association, independent of the photo's organized folder. |
| Discovery naming | Useful suggestions are shown; low-evidence labels are filtered from the main presentation. A face-containing group is never automatically treated as one identity. |
| Album management | Create, edit description, rename, merge, delete, pin, hide empty albums, and export an album. File-changing operations have previews and recovery-aware Undo. |
| Starter albums | A fresh installation can start empty. Starter categories are an explicit choice; deleting one does not silently recreate it at the next launch. |
| Sidebar | Expanded, compact, or hidden; Ctrl+B toggles visibility. Width and section states are remembered. |
| Workspace | Adjustable details panel, focus mode, F11 fullscreen, narrower scrollbars, and responsive spacing. |
| AVIF | Recognizes `.avif` and decodes it when Pillow has AVIF support. Managed files retain their original format and bytes. |
| Storage | Writable application data is separated from program files, model resources, and photo output. |
| Offline preparation | Settings can assemble and checksum-verify explicit local model files, show readiness, and enable strict local-model operation. |
| Moving to another folder | A reviewed re-link operation reconnects metadata to an already moved or copied complete photo library. |
| Earlier data | An explicit import flow brings earlier application metadata into the new writable data folder with a safety backup. |

These changes do not make a caption model infallible or allow it to identify arbitrary people by name. You still name a person and approve reference faces. Generated album names remain proposals for you to review.

## 2. Upgrade your working V1.5 environment

### 2.1 Put the files in place

1. Close the old SmartSort window. Finish or Undo an interrupted file operation before upgrading.
2. Keep your working V1.5 folder. You can also save a metadata backup from its Settings page.
3. Create your new `v1.5.1` folder.
4. Put the new `app.py` and `engine.py` together in that folder. Both files must be from this release.
5. Keep this guide alongside them if convenient. The application does not execute the Markdown file.
6. Open the new folder in VS Code and open a PowerShell terminal.

You can reuse the environment that already runs V1.5, including its working CUDA installation. V1.5.1 adds no new required runtime package. AVIF may require upgrading the already installed Pillow package.

### 2.2 Reuse your known working environment

Your earlier messages showed the environment at `v1.3\venv`. If it is still there, use:

```powershell
Set-Location "$env:USERPROFILE\OneDrive\Desktop\v1.5.1"
& "$env:USERPROFILE\OneDrive\Desktop\v1.3\venv\Scripts\Activate.ps1"
python -c "import sys; print(sys.executable)"
python -m pip check
python app.py
```

Use the actual new folder path if it differs. The printed interpreter path should point into the environment you intended to reuse.

If PowerShell blocks activation, allow locally created scripts for this terminal session and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
& "$env:USERPROFILE\OneDrive\Desktop\v1.3\venv\Scripts\Activate.ps1"
```

You can also run that environment's Python directly, without activation:

```powershell
& "$env:USERPROFILE\OneDrive\Desktop\v1.3\venv\Scripts\python.exe" app.py
```

### 2.3 Check AVIF support

```powershell
python -c "from PIL import features; print('AVIF available:', 'avif' in features.get_supported_modules() and features.check_module('avif'))"
```

If it prints `False`, close SmartSort and run:

```powershell
python -m pip install --upgrade "Pillow>=11.3"
python -m pip check
python app.py
```

Pillow's official binary wheels gained AVIF read/write support in 11.3.0, with platform exceptions documented by Pillow. The code checks the actual decoder rather than assuming a version number guarantees support. A separate AVIF plugin is not required for the supported Windows x64 Pillow wheels. [Pillow AVIF release notes](https://pillow.readthedocs.io/en/stable/releasenotes/11.3.0.html#avif-support-in-wheels)

If captioning already worked in V1.5, keep its installation. If you had not installed caption support, the additional package is:

```powershell
python -m pip install "transformers==4.57.3"
python -m pip check
```

Keep your working matched `torch`/`torchvision` pair. You do not need to reinstall CUDA packages, PyInstaller, Qt, FlashAttention, or `accelerate` for this source upgrade.

## 3. Fresh installation on another Windows computer

The tested dependency set below uses **Python 3.12, 64-bit**. Your earlier Python listing included 3.12. Use it for a new environment rather than relying on whichever version `python` happens to launch.

For a new **CPU-only** environment, open PowerShell in the folder containing the two source files:

```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install torch==2.5.1 torchvision==0.20.1 --index-url https://download.pytorch.org/whl/cpu
.\venv\Scripts\python.exe -m pip install "open_clip_torch==2.30.0" "transformers==4.57.3" "numpy==2.3.5" "Pillow==13.0.0" "scikit-learn==1.8.0" "pywebview==6.2.1" "opencv-python==4.10.0.84" "pillow-heif==1.9.0"
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe app.py
```

These commands install Python packages from the internet. The AI weights are a separate setup step described below. An offline executable will eventually include the needed runtime and local model assets; the three files supplied here do not do that by themselves.

The CPU PyTorch command is intended for a **new CPU environment**. For your existing RTX 3050 environment, retain the working GPU packages. For a new GPU environment, obtain a compatible matched torch/torchvision command from the official [PyTorch installation guide](https://pytorch.org/get-started/locally/).

Install one OpenCV distribution in an environment. The Windows instructions use `opencv-python`; the Linux test environment used `opencv-python-headless`. Both provide the `cv2` module, and installing both into the same environment is unnecessary.

On Windows, the interface uses pywebview with Edge WebView2. If the required WebView2 Runtime is absent, installing Python packages alone will not supply it. Microsoft's [WebView2 distribution guide](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) explains the runtime and offline installer options. A future SmartSort installer must handle that prerequisite.

## 4. Where your data lives now

V1.5.1 distinguishes three locations:

| Location | Contents | Behavior |
|---|---|---|
| Program/resource folder | Source files now; executable and bundled resources later | Treated as a resource location, not the normal place to write user metadata. |
| Application data folder | SQLite database, people references, preferences, category definitions, logs, backups, model assets, renderer state | Writable per-user storage. On Windows, normally `%LOCALAPPDATA%\SmartSort`. |
| Photo output folder | Organized copies of your photographs | A location you choose. The default for a new setup is normally your home `Pictures\SmartSort` directory. |

Settings shows the actual paths used by your installation. No source-code edit to a hard-coded `C:\Users\Nakshatra\...` path is required on a different computer.

### Your old photos do not disappear because the version folder changed

The output folder can be remembered in preferences, and it can be shared across application versions. A new source folder does not imply a new empty library. V1.5.1 also deliberately uses a stable per-user data location rather than creating independent metadata every time the program folder is renamed.

When source files are placed in a previous application's folder and the new data directory is empty, the engine can copy the previous local metadata into the new data directory. It preserves the old files. If you use a separate new version folder, import the previous application's data explicitly.

### Import your V1.5 data from a separate folder

1. Close the old SmartSort window.
2. Launch V1.5.1.
3. Open **Settings → Import earlier version…**.
4. Select the folder that actually contains the old `embeddings.db`, `categories.json`, and preferably `preferences.json`. This is the application data folder, not the `venv` folder and not simply the photo output folder.
5. Review the counts and replacement warning.
6. Apply the import.

Import replaces current application metadata after creating a safety backup. It is not a merge between two independent people/category databases. It preserves the previous output preference when available. Full photo files remain in their current location, and the source metadata files are preserved.

Old Undo history is retired during an explicit import because it describes filesystem operations from another metadata state. The imported people references, definitions, cache, and other compatible library metadata remain available. An interrupted category or rename operation must be recovered before importing that state.

### Optional: try a completely separate test profile

To try the new interface without using your normal metadata, set a different data directory for this terminal session:

```powershell
$env:SMARTSORT_DATA_DIR = "$env:LOCALAPPDATA\SmartSort_V151_Test"
python app.py
```

In the app, select a separate photo output folder such as `C:\Users\Nakshatra\SmartSort_V151_Test_Photos`. Then import a small set of copies for testing. The environment variable changes metadata storage; you still choose the photo destination in the app.

To return to the normal profile in that terminal:

```powershell
Remove-Item Env:SMARTSORT_DATA_DIR
python app.py
```

The override must be an absolute directory. It is useful for development and testing, and is not required for ordinary use.

## 5. Everyday user guide

### Organize photos

1. Click **Organize photos**.
2. Choose supported image files or a folder.
3. Check the output destination. Use a writable local folder. A plain folder outside OneDrive is a good way to reproduce or avoid the sharing-lock problem encountered in your earlier tests.
4. Start the scan.
5. Browse the resulting albums, People views, and Discoveries.
6. Open **Details** if the task reports a skipped, failed, or partially completed operation.

The program copies photographs into its output library. It does not rename, move, or delete your original source photographs. A successful copy is verified against the source content hash before it is treated as completed.

You can stop a task. Completed copies and completed metadata updates are retained where the operation supports partial progress. A stopped operation is not equivalent to rolling everything back. Use the task result and Undo where offered.

### Browse photos

- **All photos** shows the managed library.
- **People** shows photos associated with enrolled people.
- **Albums** shows scene categories and collections.
- **Discoveries** shows related photos that have not been promoted into ordinary albums.
- **Review copies** shows duplicate decisions.
- **Activity** shows recent operations and the available Undo action.

Open a photo for a larger view. Use the mouse wheel to zoom, drag to pan, and the arrow keys to move through the displayed page. The details panel provides photo information and available actions. Gallery pages contain up to 48 photos rather than loading 5,000 full previews at once.

### Search and filters

Use **Describe** search for a visual query such as “aircraft on a runway” or “people at a dinner table.” Use **Filename** search for a known file name. Search results depend on the CLIP representations and available descriptions; this is not exact object detection.

People filters can require **all selected people** or **any selected person**. Favorites, timeline display, sorting, and gallery density remain available.

## 6. Hide and arrange the panels

| Control | Action |
|---|---|
| Top-left sidebar button | Hide or restore navigation. The button remains accessible when the panel is hidden. |
| Ctrl+B | Toggle the sidebar. |
| Layout controls in Settings | Choose expanded, compact, or hidden navigation. |
| Sidebar edge | Drag to change its width; the separator also supports keyboard adjustment. |
| Details-panel edge | Adjust the photo inspector width. |
| People / Albums / Discover headings | Collapse or expand that navigation section. |
| Focus button / Ctrl+Shift+F | Give the photo area more room by hiding surrounding panels. |
| F11 | Toggle the native application's fullscreen state. |

Sidebar mode, panel widths, collapsed sections, and focus state are saved. Theme, photo density, timeline display, sorting, and details-panel preferences continue to be saved too.

Compact mode saves space while keeping navigation available. Hidden mode is useful while viewing a photo collection. F11 changes the native window; focus mode changes the layout inside the window.

## 7. Add and manage people

### Add someone using two photos

1. Open **People → Add person**.
2. Enter the person's name.
3. Choose at least **two different photographs** containing that person.
4. For each reference image, select the correct detected face. In a group photo, approve only the face belonging to this person.
5. Save the person.
6. Use **Update people albums** to check photos that were already in the library, or scan new photos normally.

You can add more references later. Two clear photographs are a starting point; varied lighting, head angles, appearance, and age help cover conditions that two nearly identical references do not represent. Your planned 7–9 reference photographs per family member remain a reasonable way to provide variety. The application allows up to 24 distinct reference image hashes per person.

Two files with identical image bytes count as one distinct reference. Cropping or renaming the same picture is not a substitute for a genuinely different view, even where it creates different bytes. The code cannot judge whether your chosen photographs adequately cover future conditions.

With only two references, V1.5.1 uses a slightly stricter matching threshold and competing-person margin. These are conservative engineering rules, not a measured percentage accuracy guarantee. Face results can still be wrong or missed, especially with tiny faces, occlusion, blur, or very different appearances.

### What happens when multiple people appear

One photo can be associated with several enrolled people. It then appears in each relevant People view without requiring an extra physical copy for each person.

New scans also evaluate the scene category independently. For example, a photo of two enrolled family members in an office can live physically in an office album while appearing under both people. If no scene category fits, it can remain in Discoveries while still appearing in their People views.

Older photos physically stored in a `Family` folder stay there unless you explicitly organize them elsewhere. Upgrading or rescanning does not silently move your existing library layout.

### Correct tags and references

Use **People…** on selected photos to set their complete list of people. This editor replaces the selected photos' people tags with the checked list; the interface explains that behavior. An empty selection is an explicit correction that no enrolled person should be tagged.

The new **add to an existing person** action from a discovery has different semantics: it adds that person while retaining other tags.

From a person's profile you can rename the person, add references, remove a reference, or remove the person. Fewer than two remaining references pauses automatic recognition. Removing a person does not delete photographs.

## 8. Turn a discovery into a People collection or an ordinary album

A visual cluster means the photos have related visual or semantic representations. It does not prove they contain the same person. Several unrelated people can appear in visually similar photos, and one photo can contain several faces.

V1.5.1 can detect face presence and show how many photographs have actually been checked. Automatic face discovery is bounded: it checks at most 24 new candidate photos per scan, normally using a few varied representatives per numbered group. This keeps routine scans from performing a new full face pass over a large library on every refresh.

### Create a person from a discovery

1. Open the discovery's **People…** action.
2. Review the photo selection. Choose at least two suitable reference photos of the same person.
3. Start enrollment from those selected photos.
4. Approve the correct face in every reference.
5. Enter the person's name and save.

Only the approved reference photos in the managed library are associated by that enrollment action. The program does not label every photo in the original cluster with the new identity merely because they were grouped together. **Update people albums** can subsequently match other photos against the saved references.

### Add reviewed photos to an existing person

Select the relevant discovery photos, choose the existing person, and confirm. This is your explicit tagging decision. Other people already attached to those photos are retained, and Undo can reverse the addition.

### Keep it as an ordinary album

Use **Make an album…** and give the collection a name. A collection of photographs of a public figure, a portrait style, a sports team, or a family event can be a regular album if you prefer. You do not have to create a recognition profile for every face-containing collection.

Face-presence caching stores counts, not a persistent biometric template for every unknown person. Approved enrollment references store the face features needed for recognition in your application database.

## 9. How semantic clustering and generated names work

The existing pipeline remains:

1. Decode a bounded working image and correct EXIF orientation for analysis.
2. Compute or reuse a normalized OpenCLIP image embedding.
3. Compare it with your configured category descriptions and approved learned examples.
4. Copy the photo into a matching category when the score passes the configured threshold; otherwise, keep it in Others.
5. Group Others using visual evidence plus semantic concept evidence when hybrid grouping is selected.
6. Suggest useful names for discovered groups.
7. For unfamiliar or weakly named discoveries, optionally generate a local Florence-2 description, extract candidate phrases, and check those phrases against image embeddings.

Hybrid grouping uses average-linkage agglomerative clustering, not K-means. Its semantic component combines a fixed concept vocabulary with verified dynamic concepts. Low-confidence evidence is reduced, and visually unrelated items are guarded against being grouped only because of a generic word.

Florence-2 can propose words beyond the fixed list. This does not mean it knows every unfamiliar object correctly. It can produce a plausible but inaccurate description. The CLIP check supplies additional evidence; it does not turn a generated caption into ground truth.

The normal scan has a budget of up to 12 new automatic captions. Explicit **Analyze discoveries** can process up to 48 new captions per invocation and also refresh bounded face hints. Cached results can be reused. **Refresh names** recalculates suggestions from available evidence and is not a request to generate a new description for every photo.

For a large or mixed group, inspect individual photos. You can manually move a photo, combine groups, change grouping settings, or select photos to describe. Accepting an album name is a user decision; the app should not invent certainty where evidence is weak.

## 10. Album management

Open the Albums overview or an album's context menu to manage it. An album's friendly display name is associated with a filesystem-safe folder name; the preview shows the concrete destination.

### Create and edit

Create an album with a name and a useful description of its subject. The description is used for semantic matching. Editing it changes future matching evidence; it does not automatically rescan all existing photos.

An existing collection can remain visible even if its physical folder no longer has a current category definition, for example after restoring an older metadata backup. Such a folder can be managed explicitly instead of disappearing from the interface.

### Rename

Rename previews the proposed category and file destinations. Applying it updates managed output locations and related metadata. The originals remain unchanged. Collision-safe file names preserve explicitly kept duplicates.

### Merge

Choose the destination album and review the impact. The source's photos join the destination, its applicable learned examples are transferred, and the source category is removed. Photos with the same basename, including explicitly kept identical copies, are preserved using distinct names as needed.

### Delete

Deleting a category is an organization action. For an album containing photos, choose what happens to those managed copies:

- **Move to Others:** keep the photos for later discovery/organization.
- **Move to another album:** place them into the chosen destination.
- **Automatic reassignment:** evaluate the remaining configured categories, excluding the deleted category. Photos without a confident match go to Others.

Review the preview before applying. Deleting the category does not delete original source photographs. It also does not erase photos simply because their previous category is gone.

If a category folder contains unrelated non-photo files, nested folders, or unsafe links, the operation stops and asks you to deal with those items separately. It does not silently sweep them into another directory.

### Shared category definitions

Within one application data profile, category definitions and approved category-learning examples are shared. A category change updates those definitions, while physical photo moves affect the output library selected for that operation. The preview discloses this when relevant. Files in other output roots are not silently relocated.

### Undo and interruption

Album changes have a persistent journal. If cancellation, a sharing lock, or another error interrupts a move, completed moves can be recovered with Undo. The app will not overwrite an unrelated file to satisfy Undo.

Finish an interrupted Undo before importing metadata, restoring a backup, or re-linking the library. Otherwise the metadata operation could discard the information needed to finish recovery. This is an operational recovery constraint, not a request to delete any files.

### Starter albums, pinning, hide empty, export

A new profile offers a choice between your own albums and the original starter categories. Existing profiles keep their saved categories. **Restore starter albums** adds only missing default definitions and preserves descriptions you have already changed.

Pin an album to keep it easy to reach. **Hide empty** changes presentation; it does not remove category definitions. Export makes copies in a destination you choose while preserving the managed library.

## 11. Rename photographs without renaming their originals

1. Right-click a photo and choose **Rename…**, or select photos and use the Rename action.
2. For a single photo, enter the new name without trying to change its extension.
3. For several photos, choose a prefix and starting number.
4. Preview the resulting names.
5. Apply the rename.

The operation changes the names of managed output copies. A `.png` remains a PNG; an `.avif` remains an AVIF. Filename collisions and invalid Windows names are handled before applying. People tags, favorites, descriptions, and relevant covers follow the managed photo. Undo is available.

This operation does not recompress or convert the photo. The source filename and source bytes remain unchanged.

## 12. Duplicates, favorites, descriptions, and covers

### Exact duplicates

Exact duplicates are detected by file-content hash. Two files with the same visual image but different compression or metadata can have different hashes, so they may be candidates for similar-photo review instead.

You have the two requested decisions:

- **Keep one:** keep the existing managed copy and skip the pending extra source copy or copies.
- **Keep both:** preserve the additional managed copies with distinct names as needed. For a group containing more than two files, this option keeps all copies in the review group.

Your original source files remain in place. Rescanning the same source is designed to reuse its existing decision rather than keep creating another copy.

### Similar photos

Similar-photo checking is a separate review. A suggested pair may be a burst, an edit, or simply a similar scene; it is not proof of an exact duplicate. When you choose to keep one, other managed copies are placed in recovery storage so Undo can restore them. Source originals are untouched.

### Descriptions and learning

The app can generate a description and let you edit it. A corrected description is metadata. Manual category assignment and accepted organization decisions supply explicit category examples. The program is not continuously fine-tuning CLIP or Florence model weights in the background.

Repeated use can improve organization through saved profiles, approved examples, dynamic verified concepts, cached decisions, and manual corrections. That is narrower than an AI that retrains itself from every unreviewed prediction.

### Covers and exports

Choose album or person covers from suitable managed photos. Favorites, descriptions, and covers are stored as metadata. Export selected photos, an album, or People albums to make ordinary file copies for another use. Exports are separate from metadata backups.

## 13. Prepare the models for offline use

### The three kinds of AI resources

| Resource | Job | Storage characteristics |
|---|---|---|
| OpenCLIP ViT-B/32, LAION2B checkpoint | Image/text embeddings, categories, search, clustering evidence | About 605 MB for the selected checkpoint, plus configuration and tokenizer data. |
| Florence-2 Base-ft | Local image captions and candidate descriptive phrases | About 463 MB for weights, plus processor/tokenizer/configuration files. |
| YuNet + SFace | Detect/align faces and compute recognition features | About 39 MB combined for the two ONNX files. |

The prepared set contains roughly 1.1 GB of model resources before Python, native libraries, or the UI runtime are counted. Preparation can temporarily require additional disk space for download caches and a staging copy. This is why the source ZIP is much smaller than a future fully offline distribution.

### Prepare and verify

1. Start SmartSort while internet access is available.
2. Open **Settings** and its offline-model section.
3. Leave strict offline mode off while any missing downloads are needed.
4. Choose **Prepare offline models**.
5. Wait for the operation to finish. It can reuse compatible cached files after checksum verification.
6. Use **Verify local files** and check that all required components are ready.
7. Enable **Strict offline mode**.
8. Disconnect the computer from the internet and try a scan, a caption, and a People recognition operation.

Preparation assembles a complete explicit model directory, including tokenizer and processor resources. Copying a single `.safetensors` file is not enough. A manifest records the resources, hashes, and pinned model revisions.

Stopping preparation is cooperative. It checks cancellation between Hugging Face files and while hashing or copying files; an individual Hugging Face download already in progress may finish before Stop takes effect. Let the task finish stopping before closing the app.

The ready indicator distinguishes presence from a completed full checksum check. Verify performs the stronger check. Readiness concerns model resources; it does not replace dependency checks or a test on the actual target computer.

### What strict offline means

The engine uses verified explicit local resources. It does not silently fall back to downloading a missing model. If required resources are absent, it explains which setup step is needed. The source edition can return to online setup mode deliberately. A future frozen edition is configured to use strict local resources by default and does not offer automatic download fallback.

Sorting may still complete if an optional caption or face-discovery hint cannot run; the result reports that limitation. A missing primary image model prevents the scan from performing its core classification. Having a cached model in some unrelated folder is not equivalent to having the complete verified local bundle.

### Move a prepared model set to another source installation

Copy the complete prepared `model_assets` directory, preserving its contents, into the target installation's application data location. The Settings page shows that target path. Alternatively, a packager can place the matching resource set under the program's `models` resource folder.

Prepare the target Python dependencies separately, then verify the files there. The model set does not include your enrolled people or library metadata. Those are transferred through the metadata workflow, not by sharing model weights.

## 14. Re-link a photo library after moving it

The Settings relocation action connects metadata to a **complete folder you have already moved or copied**. It does not move thousands of photo files for you.

1. Finish current tasks and close SmartSort before using File Explorer to copy or move the full photo output folder.
2. Preserve the internal relative paths. Include hidden recovery directories if present; moving only visible album folders is not necessarily a complete library copy.
3. Reopen SmartSort with its existing application metadata.
4. In **Settings → Your library**, choose **Locate a moved library** and select the new root.
5. Review the preview and apply it.

The engine verifies the tracked relative files and hashes before updating their output root. People associations, favorites, descriptions, duplicate records, and other per-library metadata are rebound to the new location. Original source paths outside the output library are not rewritten.

Re-linking retires previous path-dependent Undo history. A partial copy, a missing recovery file, or an externally changed tracked file must be resolved before the operation can complete. The old and new directories are not merged automatically.

## 15. Backups, recovery, and logs

**Save metadata backup** creates a ZIP containing the SQLite metadata, categories, and preferences, including approved face-reference features/thumbnails. It does not include full photographs or model weights. Keep separate copies of your output photos if you need a photo backup.

Restoring metadata creates a safety backup first. It preserves current photo locations rather than trying to make filesystem changes from an old snapshot disappear. Old file-operation Undo records are retired after a restore. This prevents an old journal from acting on a newer physical layout.

A V1.5 metadata ZIP uses an earlier database schema. For the V1.5 → V1.5.1 upgrade, use **Import earlier version…** with the earlier application's actual data folder. Matching-version metadata backup/restore remains available for V1.5.1.

Logs are now in the application data directory, not necessarily beside `app.py`:

```powershell
Get-Content "$env:LOCALAPPDATA\SmartSort\sorter.log" -Tail 30
```

If you set `SMARTSORT_DATA_DIR`, use that directory instead. Settings shows the actual data path. `last_scan_report.json` contains the latest detailed scan report. Screens and report details should be checked before assuming that every optional analysis step finished just because file copying completed.

## 16. Formats and practical limits

| Item | Support / limit |
|---|---|
| Scan selection | Up to 5,000 supported image paths per scan. A selection over this limit is rejected before copying starts. |
| Clustering and several whole-library tools | Designed for up to 5,000 relevant photos; applicable operations enforce their own bounds. Keep the intended library size within that scope. |
| Common images | JPEG/JPG, PNG, WebP, BMP, TIFF/TIF. |
| iPhone images | HEIC/HEIF through `pillow-heif`, plus ordinary JPEGs. |
| AVIF | Supported when the installed Pillow build includes its AVIF decoder. |
| Videos / scripts | `.mp4`, `.mov`, `.py`, and other unsupported extensions are skipped, not executed. |
| Live Photos | The still image can be organized. Its associated movie is not grouped or managed as a Live Photo pair. |
| Multi-frame images | Analysis/preview uses the decoded primary/initial image; copying preserves the original file bytes. This is not a frame-by-frame animation or video sorter. |
| People references | Minimum 2 distinct approved photographs for active recognition; maximum 24 per profile. |
| Face working image | Bounded to 1,600 pixels on the long side; very small detected faces are not used for recognition. |
| Gallery page | Up to 48 photos. |
| Discovery overview | Paged in groups of 24. |
| Automatic caption budget | Up to 12 new captions per scan. |
| Explicit discovery caption budget | Up to 48 new captions per invocation. |
| Automatic face discovery budget | Up to 24 new representative checks per scan. |

A dedicated GPU is optional. A supported CPU environment can run all three AI tasks, with different throughput from your RTX laptop. Actual speed depends on image sizes, cache reuse, processor, storage, and whether captioning is needed.

The 5,000-image pairwise clustering array alone is about 100 MB as float32. Clustering libraries, model parameters, model activations, decoded working images, and Python add memory overhead. The application does not load 5,000 full-resolution pixel arrays at once. The capacity test is not a promise that every old Windows computer will provide an acceptable experience.

## 17. What is prepared for the future executable

The code now supplies the foundations needed for an offline Windows application:

- Resource lookup independent of your username, source folder, or current working directory.
- Writable per-user metadata and renderer storage.
- Explicit local model directories and verification of the known weights/configuration files.
- Local-only loading of CLIP, Florence, and face models when strict mode is active.
- Bundled tokenizers and processors as part of model preparation.
- Readiness reporting and actionable missing-resource errors.
- Migration and output-root re-linking instead of expecting old absolute paths to work on a new PC.
- A restricted JavaScript bridge with the native window kept private.

This release does not build or validate a Windows executable. The next packaging step still needs a clean Windows build environment, an explicit PyInstaller specification for runtime dependencies/data, a CPU deployment choice, WebView2 handling, and a test on a computer without Python or developer caches.

A PyInstaller **one-folder build** wrapped in an installer remains a practical initial route. It can give the user one installer and a normal Start-menu shortcut while keeping large model resources as installed files. The final user would not run pip commands. The model and runtime files still occupy disk space even if an installer presents them as one download.

PyInstaller documents how frozen resource paths differ from the executable path and temporary one-file extraction paths. pywebview documents its freezing considerations. Those distinctions are why writable metadata is no longer stored beside a future executable. [PyInstaller runtime information](https://pyinstaller.org/en/stable/runtime-information.html) · [pywebview freezing](https://pywebview.flowrl.com/guide/freezing.html)

## 18. Troubleshooting

**The old albums appeared.** Check the selected output folder and the application data path in Settings. Saved metadata and an existing output library are intentionally reused. Use the separate test-profile procedure if you want a blank test.

**The new window is empty even though V1.5 had people and photos.** Import the actual V1.5 data folder, then check the output location. Copying only the two Python files does not copy your enrolled people or photo library.

**A group contains faces but has the wrong people.** Face presence and visual similarity do not establish identity. Select the photos you mean, approve reference faces carefully, and correct people tags as needed.

**A person with two references is missed.** Check the face size and image quality, add varied references, and use Update people albums. Two references are permitted, but they can cover fewer appearances than a well-chosen larger set.

**An album operation reports access denied.** Close programs previewing those output files, allow sync tools to release them, and retry or Undo the incomplete operation. The earlier OneDrive issue concerned file operations, not proof that the semantic model failed. Look at the specific task error rather than assuming the model misclassified a photo.

**Undo says a destination is occupied or a photo changed.** The program refuses to overwrite an unrelated or edited file. Preserve the current files, resolve the reported collision, and retry Undo.

**AVIF is selected but cannot decode.** Run the AVIF check and Pillow upgrade command in the same environment that launches SmartSort. Restart the app after upgrading.

**A model works online but not in strict mode.** Prepare the complete explicit resource set and run verification. A partially populated Hugging Face cache is not the same as a ready model bundle.

**The Hugging Face download warns about unauthenticated access.** A token is not required by this application for these public model resources. Availability and download-rate limits can still affect online setup. Once the complete verified set is prepared, strict offline inference does not need a Hub token.

**A package import fails.** Confirm the interpreter and dependency consistency:

```powershell
python -c "import sys; print(sys.executable)"
python -m pip check
```

Then compare the installed package set with the fresh-environment instructions. Preserve a working CUDA environment instead of replacing its packages indiscriminately.

**The app cannot write metadata.** Check the data path shown in the error. Use a writable per-user directory, or an absolute `SMARTSORT_DATA_DIR` override. A future install under Program Files must not rely on writes into that installation folder.

## 19. Validation for this release

The tests use the delivered source files. Functional tests exercise real temporary files, SHA-256 hashes, and SQLite state. Deterministic model substitutes are used where the subject of a test is bookkeeping, interruption recovery, or a decision boundary; those tests do not measure recognition accuracy.

Confirmed checks include:

- Two-reference enrollment, uniqueness, removal, ambiguity rejection, and cache invalidation for the revised match rule.
- Adding a person without erasing existing tags, approved-reference-only association, and Undo.
- Cached face hints, analysis budgets, cancellation, changed-file rejection, and missing-model reporting.
- Independent people and scene-category placement, repeated scans, and preservation of existing Family folders.
- Real AVIF encoding/decoding, managed-copy rename, Undo, and unchanged source bytes.
- Album create/edit/rename/merge/delete, learned examples, covers, favorites, pinning, explicit defaults, stale previews, file collisions, and metadata restoration.
- Recovery from interrupted changes and Undo, including simulated Windows-style sharing-lock errors.
- Migration, local resource selection, strict-mode failures, and verified photo-library re-linking.
- A real 5,000-file copy/index scan with cached synthetic embeddings, followed by verification of every source and destination hash and unchanged source timestamps.
- Real average-linkage hybrid clustering for 5,000 synthetic image vectors. This checks scale and computation; it is not a 5,000-photo neural-model accuracy or speed benchmark.
- Actual pinned model preparation and CPU inference for OpenCLIP, Florence-2, YuNet, and SFace with network entry points blocked.
- Exact equality of the tested local CLIP image/text vectors with the original named-checkpoint loader, along with the same preprocessing, tokenizer output, and cache identity.

The final integrated regression run passed **115 automated tests**: 43 album/recovery tests, 30 offline-path/migration/re-link tests, 28 People/format/scan regressions, and 14 Python-bridge integration tests. The 5,000-file capacity exercise and actual model inference checks are additional to that count. Python compilation, Python 3.10 syntax parsing, extracted JavaScript syntax checking, and `pip check` also passed.

The real application interface was also exercised through **native pywebview with QtWebEngine Chromium** on Linux, with zero JavaScript page errors. This covered Ctrl+B, compact navigation, focus restore, keyboard and pointer resizing of both panels, native F11 fullscreen, real album rename/delete and Undo, reviewed two-reference enrollment, preservation of other people tags, offline-mode persistence, and missing-model verification. Desktop and narrow layouts were visually inspected at 1440×940 and 850×650, including the hidden-sidebar restore control and an open details panel. UI enrollment tests used synthetic face features; real YuNet/SFace execution was checked separately.

The execution environment for these checks is Linux with Python 3.12 and CPU PyTorch. A Windows WebView2 session, CUDA inference on your RTX 3050, and a clean offline Windows executable are separate target-environment tests. The files are tested source, not a guarantee against every possible runtime error or machine-specific dependency issue.

## 20. Source and state map

| File / data | Role |
|---|---|
| `app.py` | Self-contained HTML/CSS/JavaScript interface, native dialogs, task workers, approved image access, and restricted Python bridge. |
| `engine.py` | Image processing, CLIP/caption/face models, category decisions, clustering, metadata, file operations, recovery, migration, and offline resources. |
| `categories.json` | Saved category names and semantic descriptions. |
| `preferences.json` | Output selection, view choices, processing preferences, and strict-offline preference. |
| `embeddings.db` | Cached embeddings, output tracking, People profiles/reference features, tags, descriptions, examples, duplicate decisions, covers, and journals. |
| `model_assets` | Explicit prepared local model bundle. |
| `models` | Supported legacy/resource model location. |
| `sorter.log` | Rotating operational log. |
| `last_scan_report.json` | Latest detailed scan report. |
| `backups` | Metadata snapshots and safety backups created by the relevant workflows. |
| `webview` | Writable renderer storage. |
| Photo output folder | Managed copies of photos and, when needed, recovery files for supported Undo workflows. |

There are still two source code files to replace. The generated database, model resources, logs, preferences, and photo output are normal application data; a working offline application cannot consist solely of two tiny source files.

## 21. Primary technical references

- [Pillow AVIF support in binary wheels](https://pillow.readthedocs.io/en/stable/releasenotes/11.3.0.html#avif-support-in-wheels)
- [Pillow runtime feature checks](https://pillow.readthedocs.io/en/stable/reference/features.html)
- [OpenCLIP project](https://github.com/mlfoundations/open_clip)
- [Pinned CLIP model repository](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/tree/1a25a446712ba5ee05982a381eed697ef9b435cf)
- [Pinned Florence-2 model repository](https://huggingface.co/florence-community/Florence-2-base-ft/tree/0b03b6f15a4a211370fb204aee4e7dd48887ea37)
- [OpenCV YuNet model](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet)
- [OpenCV SFace model](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface)
- [PyTorch installation instructions](https://pytorch.org/get-started/locally/)
- [PyInstaller runtime and resource paths](https://pyinstaller.org/en/stable/runtime-information.html)
- [pywebview freezing guidance](https://pywebview.flowrl.com/guide/freezing.html)
- [Microsoft WebView2 distribution and offline deployment](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)
