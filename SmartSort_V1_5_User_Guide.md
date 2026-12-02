# SmartSort V1.5 — complete user guide and technical notes

SmartSort is a local desktop photo organizer. It copies photographs into an organized output library, recognizes enrolled family members, groups related unclassified images, and lets you review and correct the results. V1.5 adds selective AI descriptions and new discovery concepts, output-only photo renaming, similar-photo search, album covers, exports, activity history, and metadata backup/restore.

The program has **two runtime source files: `app.py` and `engine.py`**. All HTML, CSS, and JavaScript are embedded in `app.py`; no separate website, Node.js installation, web server, or paid AI API is required. This Markdown guide is the third supplied file and is optional at runtime. Databases, settings, cached model weights, thumbnails, logs, and your organized photographs are generated data and must be retained when you want to preserve the corresponding state.

This release is a Python desktop application. EXE packaging and shipping all model weights are deferred until you have tested it on your laptop.

## 1. What changed from V1.4

| Area | V1.5 behavior |
| --- | --- |
| Open-ended discovery | Florence-2 proposes descriptions; short phrases extracted from those descriptions must pass an OpenCLIP image/text check before becoming extra discovery concepts. |
| Selective analysis | Automatic work focuses on weakly named groups and ungrouped images. Manual **Analyze discoveries** can revisit existing groups, including confidently but incorrectly suggested ones. |
| Singleton recovery | Analysis runs the existing hybrid grouping again with the verified concepts, allowing a related isolated image to rejoin a discovery when the combined evidence is sufficient. |
| Descriptions | Generate, cache, inspect, and edit descriptions. Manual text is marked separately. Clearing a manual description reveals the stored AI description if one exists. |
| Photo names | Right-click **Rename…**, press **F2**, or use the selection toolbar. Preview single names or numbered bulk names before applying them. Only the organized output copies are renamed. |
| Undo | Renames, description edits, and manual cover changes join the existing journaled operations. The journal persists across restarts. |
| Related-photo search | Choose **Find similar photos** to rank library photos by their OpenCLIP image similarity to the selected photograph. |
| Album covers | People and category album cards have representative covers. Choose a manual cover or return to automatic selection. |
| Exports | Export selected photos, or export selected people albums as named physical folders containing copies. |
| Activity | See recent scans and journaled changes, including whether an action was undone. |
| Metadata backup | Save the database, category definitions, and preferences to a validated ZIP; preview its contents before restoring. Full photographs and model weights are not in this ZIP. |

Existing functionality is retained: family enrollment and corrections, HEIC/HEIF, text search, favorites, people filters, exact duplicates, potential similar-copy review, supervised category preferences, discovery acceptance/merging, source-preserving copies, cancellation, persistent caches, and the 5,000-image operation limits.

## 2. Upgrade a working V1.4 installation

### Recommended: reuse the working environment

1. Close SmartSort completely.
2. Keep backup copies of the old `app.py` and `engine.py`.
3. Replace **both** with the V1.5 files, using those exact names.
4. Keep `embeddings.db`, `categories.json`, `preferences.json`, the `models` folder, and your photo output. Family references and learned preferences live in the database.
5. Open the VS Code PowerShell terminal in the application folder and activate the working environment if needed.

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install "transformers==4.57.3"
python -m pip check
python app.py
```

If the terminal already displays `(venv)`, omit the activation line. The one new explicitly requested package for this upgrade is **Transformers 4.57.3**. Pip also installs or adjusts its dependencies, including the compatible tokenizer/Hugging Face packages. This does not mean only one distribution will appear in pip's output.

Keep your existing working CUDA PyTorch/torchvision installation. The caption upgrade does not require reinstalling it, `accelerate`, `einops`, FlashAttention, an API key, or new UI packages. The native Florence implementation in the pinned Transformers release was tested with the existing OpenCLIP package.

If activation is blocked by PowerShell policy, you can use the environment's Python directly:

```powershell
.\venv\Scripts\python.exe -m pip install "transformers==4.57.3"
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe app.py
```

### If you made a separate `v1.5` folder

You may run the new files using the Python executable from your existing environment. Substitute its real location; an example path is not a promise that a `venv` folder exists there:

```powershell
& "C:\full\path\to\your\working\venv\Scripts\python.exe" -m pip install "transformers==4.57.3"
& "C:\full\path\to\your\working\venv\Scripts\python.exe" .\app.py
```

To carry over V1.4 state, close the old application and copy `embeddings.db`, `categories.json`, `preferences.json`, and the `models` folder into the new application folder before the first launch. Keep the existing sorted-output folder in place and select that same destination. Do not move or copy a virtual environment as a migration method; reuse its executable or create a new one.

Output tracking, favorites, and some overrides are tied to the full output-folder path. Selecting a different folder creates a different tracked library; it does not automatically migrate photographs or rewrite every old path. Family profiles and category definitions are application-level data, so they are available after the database/category files are carried over.

The first V1.5 launch over an older database creates `embeddings.pre_v1_5.db` once, before its additive schema migration. An existing backup with that name is preserved. Upgrading a still older database may also create the earlier `embeddings.pre_v1_4.db` backup.

## 3. Fresh installation on another Windows computer

These commands give a reproducible **CPU setup** using the main package versions exercised during testing. A GPU is optional. Prefer Python 3.12 for this pinned fresh setup; your earlier runtime list included it. This does not require changing the Python version in your already working environment.

Place `app.py` and `engine.py` in a writable folder, open that folder in VS Code, then run:

```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install torch==2.5.1 torchvision==0.20.1 --index-url https://download.pytorch.org/whl/cpu
.\venv\Scripts\python.exe -m pip install "open_clip_torch==2.30.0" "transformers==4.57.3" "numpy==2.2.6" "Pillow==13.0.0" "scikit-learn==1.8.0" "pywebview==6.2.1" "opencv-python==4.10.0.84" "pillow-heif==1.9.0"
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe app.py
```

The CPU PyTorch command is for a **new CPU environment**. Using it inside your working GPU environment would replace the GPU build. To create a new GPU environment instead, use a matched torch/torchvision CUDA command from the official [PyTorch installation instructions](https://pytorch.org/get-started/locally/) appropriate to your NVIDIA driver; the rest of the application packages are the same. Do not install a second OpenCV distribution alongside one that already works: the test host used `opencv-python-headless` because it is Linux, while the Windows command above uses `opencv-python`.

If `py -3.12` is unavailable, list installed runtimes with:

```powershell
py -0p
```

Install Python 3.12 or use an appropriate existing runtime/environment. The full pinned fresh-install example above was exercised under Python 3.12; it is not a claim that every pinned package has wheels for every Python release.

On Windows, pywebview also needs its native web renderer. If startup specifically reports that WebView2 is missing, install the Microsoft WebView2 Runtime. That native runtime is separate from pip. A computer on which your V1.4 HTML interface already works normally has the required renderer.

### Optional environment check

```powershell
.\venv\Scripts\python.exe -c "import sys, torch, transformers; from transformers import Florence2ForConditionalGeneration; print(sys.version); print('Transformers:', transformers.__version__); print('CUDA available:', torch.cuda.is_available())"
```

`CUDA available: False` is valid for the CPU setup. Models are loaded when their features are used, so this import check does not download the Florence weights.

## 4. First launch and model downloads

SmartSort remembers your chosen destination. With no saved preference it reuses an existing local `sorted_output` folder, or proposes `Pictures\SmartSort` under your user folder. You can continue using the destination that worked in your earlier test:

```text
C:\Users\Nakshatra\SmartSort_Test
```

A writable local output folder is a useful choice when a synchronized folder has caused Windows access errors. Changing the destination switches libraries; it does not move the old library.

| Model | Purpose | Download behavior |
| --- | --- | --- |
| OpenCLIP `ViT-B-32 / laion2b_s34b_b79k` | Existing classification, visual-language search, image features, grouping, and concept verification | Reuses the existing compatible cache; downloads weights if absent. |
| OpenCV YuNet + SFace | Existing face detection and enrolled-person recognition | Reuses the `models` folder; approximately 39 MB for the two checked model files if absent. |
| `florence-community/Florence-2-base-ft` | New descriptive caption generation | Pinned checkpoint revision `0b03b6f15a4a211370fb204aee4e7dd48887ea37`; about 469 MB including processor/tokenizer files. |

The actual Florence safetensors file used in testing is 463,178,864 bytes. The model uses native Transformers classes with `trust_remote_code=False` and safetensors. It does not fetch and execute custom model Python files.

The first description request can spend time downloading and loading Florence. The interface remains responsive because model work runs in a worker. Cancellation is cooperative; a current model download, decoder operation, or native inference step may need to return before it stops. After compatible weights are cached, processing uses local models and does not upload your photographs to a captioning service. Copying only the two Python files to a completely new computer does not copy those weights.

A missing optional caption model or failed download is reported. Successfully copied and sorted photos remain usable. You can switch automatic caption analysis off under Advanced and use ordinary sorting while fixing the caption installation.

## 5. Simple everyday guide

### Import and organize

1. Open the import panel and choose a folder or individual photographs.
2. Check the output destination.
3. Click **Organize photos**; leave Advanced settings at their defaults initially.
4. Browse the library, People, Albums, Discoveries, and duplicate review.
5. Check Details if the status says any items need attention.

Supported originals are read, decoded, classified, copied, and byte-verified. They are not moved, renamed, or deleted by the application. A repeated scan remembers copies already completed and duplicate decisions already made. Cancellation keeps finished copies and caches; a later scan can continue.

### Browse, select, and inspect

The photo gallery uses pages of 48 thumbnails. Discovery cards are paged separately. The UI does not load 5,000 full-resolution photographs into a single page.

Click a photo to inspect its metadata. Open the viewer for a larger image, navigate with the viewer arrows or keyboard arrows, zoom with its controls/mouse wheel, and drag while zoomed to pan. Escape closes the viewer. Shift supports range selection; Ctrl+A selects the current visible page. Use the selection toolbar for actions that apply to multiple selected photos.

Favorites, filters, timeline/density options, theme preferences, and People views remain available. Capture date comes from EXIF where available, otherwise file modification time; import time is stored separately.

### Search

The search box accepts visual descriptions such as `airplane on a runway`, `chess pieces on a board`, or `people having dinner outdoors`. OpenCLIP ranks matches by similarity. Use People filters when you want a particular enrolled person: the generic text encoder does not know that your private profile name corresponds to a face.

People filters can require all selected people or any selected person. Combine these filters with a scene description to find a group of family members at a beach, for example.

Search scores are ranking scores, not percentages of correctness. Results can include loosely related photos, especially toward the bottom of the ranking.

## 6. Discoveries, captioning, and the chess case

### How the pipeline works

1. OpenCLIP first compares a photo with the existing category descriptions and applicable approved examples.
2. Enrolled family associations are handled by the existing face pipeline; unrecognized people follow ordinary scene/category sorting.
3. Photos without a sufficiently confident category remain under `Others`.
4. Hybrid discovery grouping combines visual similarity with semantic evidence from the original concept vocabulary.
5. For selected uncertain discoveries, Florence describes representative photos and isolated images.
6. The app extracts short candidate phrases from the generated text. OpenCLIP checks each phrase against the photo; a caption alone is not accepted as proof of an object.
7. Verified concepts join the discovery vocabulary. Hybrid grouping and suggested naming can then use the added evidence.
8. You accept a discovery or type the category name you prefer. This explicit decision supplies approved category examples.

The existing built-in vocabulary is retained, rather than expanded with a long hand-maintained list of objects. Generated, verified phrases and your own category names can add relevant concepts. The runtime caps dynamic concepts at 512, ranked by their support/recency. A generic English phrase filter is used; no extra language-model package is installed to extract noun phrases.

The grouping algorithm remains average-linkage agglomerative clustering. Default hybrid distance is 0.35 with semantic weight 0.60. Visual evidence still matters: matching a word does not force completely unrelated photos into the same cluster. Those settings are implementation details available under Advanced; normal use should not require tuning them.

### Automatic versus explicit analysis

| Action | What it does | Changes photo locations? |
| --- | --- | --- |
| Normal scan with automatic captioning | After new photos enter Others, examines weak discoveries and isolated photos; generates at most 12 new captions in that scan. | It may reorganize managed copies within Others. |
| **Analyze discoveries** | Re-examines discoveries including existing strong suggestions; generates at most 48 new representative/singleton captions per click and reuses cached ones. | It may reorganize managed copies within Others and update suggestions. |
| **Refresh names** | Recomputes names using currently available concepts and the photos already in each group. | No. |
| **Describe** selected photos | Generates/reuses descriptions and verifies their candidate words. | No automatic move from this action alone. |

A larger group contributes up to three representative images, chosen to include different appearances. Ungrouped photos are individual candidates. Analysis visits groups in rounds so that one group does not use the entire budget before others receive a representative. Already cached representatives can be reused without another generation. If analysis reports more remaining discoveries, run it again. The first pass does not attempt to caption all 5,000 photographs.

A strong but wrong old suggestion can be skipped by the selective automatic pass. **Use Analyze discoveries to revisit it explicitly.** Refresh names alone cannot invent an unseen concept or repair a file that never moved.

### Retest your chess photographs

1. Select the same output library that contains the existing chess discovery and the isolated chess photo.
2. Open Discoveries and click **Analyze discoveries**.
3. Allow the first Florence download if necessary.
4. Inspect the generated descriptions and the updated suggestions/group membership.
5. Accept a suitable suggestion, or rename the proposed category to `Chess` yourself.

In an actual CPU test for this release, two different public chess photographs produced descriptions containing “chess board.” Both phrases passed OpenCLIP verification. Analysis moved the isolated photo into the existing discovery and made **Chess Board** its top strong suggestion; a car photo stayed outside that group. This demonstrates the complete implemented flow. It does not guarantee the same outcome for every angle, blur level, crop, or object.

Single isolated images can receive a description and verified concepts in the inspector. A one-photo item does not automatically become a named multi-photo discovery. Generated wording can differ from your preferred album name, and uncertainty can leave a photo in Others.

## 7. Descriptions and learning

Select a photo and use **Describe** to generate or retrieve its local AI description. The inspector distinguishes AI text from your edited text. Editing a description saves an app metadata override; it does not write EXIF, alter image bytes, or rename a file. Descriptions are limited to 2,000 characters for manual input.

**Restore AI** clears the manual override. If no AI caption has been generated yet, there is no stored AI text to reveal; use Describe afterward. Editing or undoing a description clears its old verified concept evidence so words from the previous text are not treated as still verified. Describe/Analyze verifies the current text again. Undo restores the prior text state.

Captions are cached by photo-content hash, model revision, and caption configuration. A rename therefore reuses the same caption. Two byte-identical kept copies share their description/people/favorite metadata within the applicable library; their filenames can still differ. A changed or recompressed image has a different hash.

### What the program learns

SmartSort records your explicit category decisions: accepting a discovery, moving photos into a category, and correcting a previously assigned category. Similar future photos receive a small bounded adjustment from those approved examples. Undo of a category move restores the relevant learning state as well as the file locations.

Automatic predictions and generated captions do not become approved category examples. The neural network weights are not retrained in the background. Verified generated concepts improve discovery evidence; explicit approvals establish your category preferences. Manually editing a description is not equivalent to enrolling a face or approving a category.

## 8. Rename one photo or many

### Rename a single photo

1. Select an organized photo.
2. Right-click and choose **Rename…**, or press **F2**.
3. Enter the new base name; the original extension is shown separately and preserved.
4. Click **Preview names**, check the result, then choose **Rename copies**.

For example, an organized `screenshot.png` can become `Chess match.png`. The input `screenshot.png` stays where it was with the same name and bytes. The output file's image contents, format, and modification time are preserved.

### Bulk renaming

Select several photos, open Rename, enter a prefix and starting number, then preview. A prefix `Holiday` can produce `Holiday_001.jpg`, `Holiday_002.heic`, and so forth. Each photo retains its own extension. Preview order defines the numbering order.

Invalid Windows characters, reserved device names, unsafe paths, and excessively long names are rejected. Existing names are not overwritten; the preview proposes collision-safe suffixes. If a photo or destination changes after the preview, the app stops and asks for a fresh preview instead of applying a stale plan. Previews expire after ten minutes.

The engine updates managed-file tracking and album-cover references during the move. Favorites, people associations, cached image vectors, descriptions, and duplicate identity follow the content hash. A differently named duplicate remains an exact duplicate if its bytes match.

Use **Undo** or Ctrl+Z to restore the latest journaled rename. A multi-photo rename is one journaled operation. If cancellation or a file lock interrupts a rename, completed work and recovery information remain; Details explains the result. Undo can restore a copy held in the app's temporary rename staging folder. Do not manually remove that staging folder while recovery is needed.

## 9. Find similar photos and choose album covers

**Find similar photos** ranks other library photographs using image embeddings. The selected file itself is excluded. Another deliberately kept exact copy can appear because it is a distinct visible file. This feature helps you find the same subject, scene, or visual style; a low-ranked result need not actually contain the same object.

It does not run duplicate cleanup or hide files. **Review copies** is the separate workflow for deciding Keep one/Keep both.

People and category album cards receive automatic covers from existing cached embeddings, using a representative image near the album's mean. If usable vectors are missing, the app can fall back to a stable filename-based choice; opening Albums does not launch a model download just to choose a cover. Manual **Use as album cover** applies to an album containing that photo. **Auto cover** clears the override. Cover changes can be undone.

## 10. Family members

Your intended **6–7 family members with 7–9 varied reference photographs per member** fits the workflow. At least three distinct usable references are required for an active profile; the implemented maximum is 24 per member.

Use People to add a name and choose references. When a reference includes multiple detected faces, select the correct one. Photos without usable faces are not silently accepted. Choose clear, varied poses and lighting rather than several identical copies.

YuNet detects faces and SFace compares them with the enrolled references. A group photo can belong to several people albums. These are virtual views over associations, so appearing in two people albums does not require two physical output files. Unknown people continue through normal scene/category classification.

Correct a mistaken association by editing the photo's People tags. Saving an empty set explicitly means none of the enrolled people, and later rechecks preserve that override. A manual tag does not become a face-training reference automatically. Use the separate add-reference action and approve the face if you want to strengthen a profile.

Recognition is not guaranteed for occlusion, very small faces, unusual lighting, large age changes, or similar-looking relatives. This release preserves the working recognition model; it does not claim a new measured family-recognition accuracy percentage.

## 11. Duplicates: Keep one or Keep both

| Type | Detection | Keep one | Keep both |
| --- | --- | --- | --- |
| Exact duplicate | SHA-256 of identical file bytes | Keeps the existing output copy and skips the pending additional source. | Copies pending additional sources using collision-safe names. |
| Potential similar copy | Conservative perceptual hashes and resized-pixel comparisons | Keeps the chosen representative visible; moves the other reviewed output copies into local recovery. | Keeps every visible member and records the decision. |

There is no third Decide later option. For a group larger than two, Keep both means keep all members. Original input files are never deleted by these choices.

Potential similar-copy detection is separate from semantic clustering: two different airplane photographs may belong to Aircraft without being duplicate copies. Run the similar-copy check from Review and inspect the candidates. Resolution/file size help suggest a representative, but do not prove that it is the better photograph.

Near-copy cleanup retains recovery files under the output directory, so it does not immediately reclaim their disk space. Undo can restore the reviewed managed copies. The checker bounds detailed candidate comparisons at 100,000; a very repetitive collection can produce partial results with a reported limit. Crops, heavy edits, and some low-detail images may be missed.

## 12. Export photographs and people albums

Select photographs and choose **Export…**, then pick a destination. SmartSort writes byte-verified copies with collision-safe names. It does not move originals or change the active library. Choosing the active managed library or a subfolder within it as the export destination is rejected to avoid mixing exports with tracked imports.

In People, choose **Export albums** and select the members to export. Each gets a named physical folder. A group photo associated with two exported people is copied into both folders. If you deliberately kept two byte-identical copies in the library, both visible files are exported into each applicable person's folder. The export respects your Keep both decision.

Export includes photo files with their current organized filenames. It does not embed SmartSort favorites, descriptions, face vectors, or virtual people tags into the image files. Repeating an export can add collision-suffixed copies at the chosen destination. Exported copies are not removed by the library Undo button.

## 13. Activity, Undo, backup, and restore

### Activity and Undo

Recent activity shows up to 100 entries in the interface. Undo acts on the latest active journaled action in the selected output library and persists across restarts. Supported actions include manual category moves, accepted discoveries, discovery merges, favorites, people-tag changes, potential similar-copy review, renames, description edits, and cover changes.

Undo is not a full filesystem time machine. Automatic scans/regrouping, exact-duplicate choices, profile editing, generated captions, exports, and metadata restore are not rolled back by this button. External file edits or occupied destinations can prevent a restoration; the app reports the conflict instead of overwriting an unrelated file. Undoing a discovery acceptance leaves the category definition available.

### Save a metadata backup

In Settings, choose **Save metadata backup…** and a ZIP filename. Existing backups are not silently overwritten. The archive contains:

- A consistent SQLite snapshot: indexes, cached vectors/captions, preferences stored in tables, favorites, people associations, approved category examples, and history.
- Category definitions and interface preferences.
- Saved family reference embeddings and their small reference thumbnails, which are part of the database.
- A manifest with file sizes and checksums.

**It does not contain your full photographs, recovery-photo files, or model weights.** Keep a separate backup of the original photos and the output folder. A metadata archive includes private family-reference data and should be treated as personal data.

### Restore metadata

Choose **Restore a backup…**, select a SmartSort ZIP, and read the preview before choosing **Restore metadata**. The app validates fixed archive contents, size limits, checksums, the SQLite structure, and the schema. It creates a separate `backups\SmartSort_before_restore_....zip` safety snapshot before changing live metadata.

Restore returns stored metadata/categories/preferences to the snapshot's state while keeping the current photo destination. Current managed-file tracking is reconciled with the photo files actually present, including renames performed after the backup. Photo files are not rolled back or recreated. Previous Undo history is retired into activity because replaying old filesystem Undo against current photo locations would be unsafe. Incomplete rename recovery must be resolved with Undo before restore.

The archive must match this version's schema; this is not a universal import format for arbitrary older/newer databases. The metadata limit is 512 MiB expanded. Copying a metadata backup to a different computer is also not a full library migration: photos/model weights remain separate, and absolute-path-specific state is not automatically rebased to a different directory.

If restoration fails during its commit, the engine attempts to restore the prior metadata and reports the safety-backup path. A persistent disk or permission error can still require manual recovery from that snapshot. No software can promise successful writes to an unavailable filesystem.

## 14. Limits, formats, and performance

Supported extensions: `.jpg`, `.jpeg`, `.png`, `.webp`, `.bmp`, `.tif`, `.tiff`, `.heic`, and `.heif`. HEIC/HEIF requires pillow-heif. A recognized extension does not guarantee valid image contents; malformed files are reported individually. The app processes a still image, not every frame of a multipage/animated format.

`.py`, `.mp4`, and other unsupported types are skipped. A selected Python file is not executed. iPhone Live Photo video components are not imported as videos.

| Operation | Bound |
| --- | --- |
| Selected supported inputs per scan | 5,000; larger selections are rejected before model loading/copying. |
| Discovery clustering / text search / image-neighbor search / family rechecks / near-copy checks | 5,000 relevant photographs per bounded operation. |
| Automatic new captions after a scan | Up to 12. |
| Explicit Analyze discoveries | Up to 48 new representative/singleton captions per click; caches are reused. |
| Explicit Describe selection | The selected valid outputs, up to the 5,000-photo selection limit; can be slow and cancelled. |
| Active discovery concepts added from captions/categories | Up to 512 beyond the fixed original concepts. |
| Family references per profile | 3 usable minimum, 24 maximum. |

Five thousand full-resolution HEIC files still require considerable time and disk I/O. Captions are more expensive than one OpenCLIP embedding. A pairwise float32 grouping matrix for 5,000 items alone occupies approximately 100 MB, with additional memory for models, clustering, and decoding.

On an RTX 3050 with 4 GB VRAM, the implementation avoids keeping both main neural models active on the GPU at once: it parks OpenCLIP on CPU for caption generation and parks Florence on CPU before OpenCLIP verification. Florence generates one photo at a time; a CUDA memory-allocation/generation failure is handled with a CPU retry. Ordinary OpenCLIP batching retains its adaptive memory fallback. The actual Windows/CUDA path still needs your laptop test; the measured release tests used CPU.

A CPU computer can run the application, with slower inference. In the three-photo real-model test, generating three Florence captions took about 18.8 seconds on the test CPU, and the combined process peaked around 2.4 GiB resident memory. Those measurements describe that test, not a speed or memory guarantee for every computer/image selection.

## 15. Troubleshooting

**My old chess group still says Circuits.** Use Analyze discoveries, not only Refresh names. Automatic selection may skip an existing strong suggestion. Inspect the descriptions and Details; a concept that fails verification will not be added merely because a caption mentions it.

**Florence could not import.** Confirm that the Python executable running `app.py` is the same environment where `python -m pip install "transformers==4.57.3"` completed. Run `python -m pip check`. An incompatible torch/torchvision pair can also break image-model imports; preserve or restore a matched pair.

**The first description takes a long time.** The weights and processor files may still be downloading. Later requests reuse them, and repeated descriptions reuse the saved text. The progress message identifies the caption stage. A public-Hugging-Face rate-limit warning is separate from a failed scan; an account token is not required by this app for these public weights.

**A scan reports optional description errors.** Open Details. The successful ordinary sorting work is retained. Turn off automatic captioning if you want to keep importing while troubleshooting, then use Analyze discoveries later.

**A file remains outside its group.** Read Details and `sorter.log` to distinguish a placement/permission error from insufficient similarity evidence. Refresh names changes suggestions only. Analyze/regroup retries grouping; a persistent Windows lock may require closing the program holding the file or choosing a writable destination.

**Rename stopped halfway.** Check Details and use Undo. Do not delete `.smartsort_rename` while it contains a recoverable photo. An interrupted operation can have both completed names and staged copies; the journal tracks them.

**My family profiles disappeared after putting the files in a new folder.** That folder has a different database. Close both copies of the app, carry over the intended `embeddings.db` and category/preferences/model data, and select the original output path.

**I restored metadata but renamed files did not get their old names back.** Expected: metadata restore preserves current photo files and reconciles tracking. It is not a photo snapshot. Use Rename Undo before retiring its journal, or use an actual photo backup for filesystem recovery.

**A face or description is wrong.** Correct People tags or edit the description. Add a deliberate reference for face recognition; approve/move the category to teach category preference. These are different actions and have different effects.

Useful PowerShell diagnostics from the application directory:

```powershell
python -c "import sys; print(sys.executable)"
python -m pip check
Get-Content .\sorter.log -Tail 30
Select-String -Path .\sorter.log -Pattern "caption|semantic|fallback|error|warning" | Select-Object -Last 20
```

## 16. Validation and practical testing scope

**130 automated regression tests passed** against the final integrated files. The native interface was also exercised through the real pywebview/Qt/Python bridge with no JavaScript errors in the successful workflows.

| Check | Result and actual scope |
| --- | --- |
| Core engine regressions | 14 passed: migration, exact-byte handling, cancellation, copy integrity, and bounded input behavior. |
| Retained library features | 31 passed: search, approved-example adjustments, favorites, people overrides, near-copy decisions, and Undo. |
| Discovery regressions | 3 passed, including a simulated Windows placement failure with names based on the files actually present. |
| New caption workflow regressions | 15 passed: selective limits, caching across rename, manual text/Undo, verification failure, cancellation, source protection, and keeping ordinary sorting usable when the caption model fails. Neural outputs are controlled seams in these unit tests. |
| New file-management regressions | 36 passed: single/bulk/case-only rename, collisions, restart/interruption recovery, kept-copy identity, rescan idempotence, covers, exports, malformed backups, restore validation, rollback, and closing temporary SQLite handles. |
| Python/UI bridge regressions | 31 passed: retained operations plus restricted paths, selection limits, stale previews, descriptions, exports, and metadata restoration. |
| Actual Florence + OpenCLIP | Three public JPEG fixtures generated real CPU captions; both different chess images produced verified chess-board concepts. Cached repeat generated no new captions. Analysis joined the isolated chess image to the existing group, suggested Chess Board, and left the car separate. |
| Actual family and format pipeline | OpenCLIP, YuNet/SFace, JPEG/HEIC decoding, selected reference faces, family associations, duplicates, text search, manual correction/Undo, and persistent rescans passed after the dependency upgrade. |
| Native desktop workflows | 19 broad workflow groups passed with real models, followed by seven targeted checks covering the export correction, metadata restore, bounded discovery pagination, stale confirmations, and layout. Some checks overlap; these were not a single uninterrupted 26-step run. |
| Native paging and layout | 62 discovery groups rendered as 24/24/14 cards, with working navigation. A 125-photo metadata restore preserved all photo bytes. The 850 × 650 gallery fit its viewport. |
| 5,000-image capacity | 5,000 real tiny PNG files with injected cached image features were copied, tracked, and grouped by actual scikit-learn into ten groups of 500. All original hashes and modification times were preserved. |
| Repeat scan and over-limit selection | The repeat recognized all 5,000 as already sorted. A 5,001-input selection was rejected before model loading/copying. |

The capacity run took about 22.0 seconds for the first scan and 8.5 seconds for the repeat on the test host, with a peak process size of about 725 MiB for that cached-feature scenario. **It was not 5,000 full-resolution images inferred through neural models.** Automatic captioning was disabled for that capacity measurement and tested separately through actual generation and bounded-work regressions.

The actual runtime was **Python 3.12 on Linux CPU**: torch 2.5.1, torchvision 0.20.1, OpenCLIP 2.30.0, Transformers 4.57.3, NumPy 2.2.6, Pillow 13.0.0, scikit-learn 1.8.0, OpenCV headless 4.10.0.84, pillow-heif 1.9.0, and pywebview 6.2.1. Both source files were also parsed for Python 3.10 syntax compatibility. Native tests used Linux Qt with file-dialog selections supplied by the test harness; these Qt test packages are not added requirements for your existing Windows installation.

Windows sharing/permission failures were simulated to test retries and recovery. The actual Windows WebView2 runtime, OneDrive behavior, NVIDIA driver, and RTX 3050 CUDA path were not available here. Public face fixtures and variants test integration, not a measured real-family accuracy rate. Caption tests use public photographs, not your original chess files. The implemented GPU fallback was reviewed in source, but this release does not claim a completed GPU benchmark or promise zero possible runtime errors on an untested machine.

For your first local trial, use a small collection: the existing chess photographs, a few aircraft images, two enrolled family members, an exact duplicate, and a resized/recompressed copy. Run Analyze discoveries on the old chess group, rename an output file and undo it, check that its original stayed unchanged, then export a people album and try metadata backup/restore. After that, test your larger folder.

## 17. Implementation map and data files

`app.py` owns the embedded HTML/CSS/JavaScript, native dialogs, thumbnails/preview responses, gallery snapshots, selection revisions, background jobs, and the explicit pywebview API. The native window stays private; the bridge exposes specific methods instead of recursively exposing the entire desktop-window object.

`engine.py` owns hashing, verified copying, SQLite state, categories, model loading/inference, family profiles, duplicate decisions, grouping/naming, descriptions, approved-example adjustments, file mutations, Undo, export, and metadata snapshots. Expensive or mutating operations share an engine lock; the UI refreshes an approved snapshot after a job completes.

| Generated item | Purpose |
| --- | --- |
| `embeddings.db` | Indexes, cached neural features/captions, family references, tags, flags, discovery evidence, duplicate decisions, and journals. |
| `categories.json` | Your category names/descriptions. |
| `preferences.json` | Last destination and interface/advanced preferences. |
| `models` | Downloaded face-model files. |
| Standard Hugging Face cache | OpenCLIP/Florence files, depending on the installed libraries' configured cache paths. |
| `sorter.log` and rotated logs | Operational diagnostics. |
| `last_scan_report.json` | Last scan counts, warnings, and failures. |
| `embeddings.pre_v1_5.db` | One-time pre-upgrade metadata backup when applicable. |
| `backups` | Automatically saved metadata safety snapshots before restore. |
| Selected output folder | Organized photo copies and local recovery/staging areas when needed. |

Metadata generally follows file-content hashes, while individual visible copies have their own path tracking. This distinction allows two kept identical copies to share a favorite/people/description state while preserving separate filenames and exact-duplicate bookkeeping. Renaming uses tracked staging and atomic directory-entry moves, with destination reservations, bounded Windows I/O retries, and verified bytes before updating tracking.

## 18. Primary references

The release-specific behavior and validation above describe the supplied source and executed tests. Model/package APIs and installation references:

- [Transformers 4.57.3 Florence-2 documentation](https://huggingface.co/docs/transformers/v4.57.3/en/model_doc/florence2).
- [Pinned Florence-2 Base-ft checkpoint](https://huggingface.co/florence-community/Florence-2-base-ft/tree/0b03b6f15a4a211370fb204aee4e7dd48887ea37).
- [OpenCLIP project](https://github.com/mlfoundations/open_clip).
- [OpenCV Zoo face recognition model](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface).
- [PyTorch previous-version installation commands](https://pytorch.org/get-started/previous-versions/) and [current installation selector](https://pytorch.org/get-started/locally/).
- [pywebview installation documentation](https://pywebview.flowrl.com/guide/installation.html).
