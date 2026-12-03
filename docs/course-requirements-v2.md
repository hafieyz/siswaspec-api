# Course requirements v2: draft for owner review

Status: **DRAFT, needs owner approval before public launch** (spec: siswaspec
`docs/specs/ai-advisor.md`, decisions Q2, Q17, Q18, Q23).

The AI advisor's **hard filters** come straight from this table. A laptop below
`minRamGb` or `minStorageGb`, without a discrete GPU where `needsDiscreteGpu` is
true, or running an OS not in `supportedOs` is never recommended. Choose
conservative minimums: a too-high minimum costs a student some choice, while a
too-low minimum costs them a laptop that can't do their coursework.

## The 8 categories

| Category | Min RAM | Discrete GPU | Min storage | Supported OS | Typical software |
|---|---|---|---|---|---|
| CS | 16 GB | no | 512 GB | windows, macos, linux | VS Code, IntelliJ IDEA, Android Studio, Docker Desktop, Python |
| Engineering | 16 GB | yes | 512 GB | windows | SOLIDWORKS, AutoCAD, MATLAB, ANSYS Student |
| Architecture *(new)* | 16 GB | yes | 512 GB | windows | Revit, AutoCAD, SketchUp, Enscape/Lumion |
| Art-Design | 16 GB | yes *(see flag 1)* | 512 GB | windows, macos | Photoshop, Illustrator, InDesign, Figma |
| Multimedia-Film *(new)* | 16 GB | yes *(see flag 2)* | 1024 GB | windows, macos | Premiere Pro, After Effects, DaVinci Resolve, Blender |
| Health-Medicine *(new)* | 8 GB | no | 256 GB | windows, macos | Microsoft 365, university LMS, Complete Anatomy, online exam software |
| Data-Science-AI *(new)* | 16 GB | no | 512 GB | windows, macos, linux | Python/Jupyter, RStudio, SPSS, Tableau, Power BI Desktop |
| Business-Humanities | 8 GB | no | 256 GB | windows, macos | Microsoft 365, SPSS (some courses), Zoom/Teams |

The minimums for the existing 4 categories (CS, Engineering, Art-Design and
Business-Humanities) are **unchanged**. The site's Quick Match reads its own copy
in `seedData.js`, not this table, so this change doesn't affect it either way.

## Why each number

### CS
- [Android Studio](https://developer.android.com/studio/install) lists 8 GB for the IDE alone and **16 GB with the emulator**. 32 GB is recommended for multiple emulators.
- [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) on Windows uses WSL 2, which lists 8 GB system RAM.

16 GB covers the emulator and Docker running side by side. Chromebooks are excluded because Android Studio and Docker Desktop don't run there properly.

### Engineering
- [SOLIDWORKS](https://www.solidworks.com/support/system-requirements) lists **16 GB minimum (32 GB recommended)** and **Windows 11 64-bit only**. There's no Mac version, and certified graphics cards are expected.
- [MATLAB](https://www.mathworks.com/support/sysreq) lists 8 GB minimum and 16 GB recommended.
- [AutoCAD](https://autodesk.com/support/technical/article/System-requirements-for-AutoCAD-2025-including-Specialized-Toolsets) is Windows-only for the full product. Autodesk recommends 32 GB and an 8 GB DirectX 12 GPU for 3D work.

SOLIDWORKS sets the floor: 16 GB, discrete GPU, Windows.

### Architecture (new)
- [Revit](https://www.autodesk.com/products/revit/product-details) is Windows-only. Third-party summaries of the 2026 requirements give **16 GB RAM minimum and a DirectX 11 GPU with 4 GB VRAM** ([Velocity Micro](https://www.velocitymicro.com/blog/revit-2026-system-requirements/)).
- Autodesk's own [accelerated-graphics guidance](https://www.autodesk.com/blogs/aec/2025/04/09/accelerated-graphics-tech-preview-revit-2026/) suggests 64 GB and 8 GB VRAM for the best experience.

⚠️ Verify the 16 GB / 4 GB VRAM figures on Autodesk's official Revit 2026 requirements page. My searches only reached secondary sources for the exact minimum.

### Art-Design
- [Photoshop](https://helpx.adobe.com/photoshop/system-requirements.html) lists 8 GB minimum and **16 GB recommended**. GPU needs are modest: 1.5 GB GPU memory minimum and 4 GB for 4K displays. Integrated or Apple silicon graphics are enough.

### Multimedia-Film (new)
- [Premiere Pro](https://helpx.adobe.com/premiere/desktop/get-started/technical-requirements/adobe-premiere-pro-technical-requirements.html) lists **16 GB for HD**, 32 GB+ for 4K, and a GPU with **4 GB+ memory** on Windows. On Mac it lists Apple silicon with 16 GB unified memory.
- [Blender](https://www.blender.org/download/requirements/) lists 8 GB minimum and 32 GB recommended, with 2 GB VRAM minimum and 8 GB recommended.

1 TB storage because video projects fill 512 GB within a semester.

### Health-Medicine (new)
- [Microsoft 365](https://support.microsoft.com/en-us/office/system-requirements/system-requirements-for-microsoft-365-for-home-use) needs only 4 GB.

8 GB allows headroom for a browser, video lectures and anatomy apps. Chromebooks are excluded because many universities' locked-down exam software doesn't support ChromeOS. Students should check their faculty's exam software.

### Data-Science-AI (new)
- [SPSS 31](https://it.cornell.edu/software-licensing/spss-licensing) lists 4 GB minimum and 8 GB recommended. That's a university IT summary; IBM's own page wasn't reachable.
- For deep learning, NVIDIA CUDA is the mature path and Apple's [PyTorch MPS backend](https://developer.apple.com/metal/pytorch) works for prototyping. Most coursework training runs on Google Colab or campus GPUs, so a discrete GPU is **not required**.
- Power BI Desktop is Windows-only, which the advisor must mention to Mac buyers. See flag 3.

### Business-Humanities
- Microsoft 365 needs 4 GB, and SPSS 8 GB recommended. These are unchanged from today.

Chromebooks are excluded because some courses use SPSS, which doesn't run on ChromeOS.

## Flags for your decision

1. **Art-Design `needsDiscreteGpu`.** It's `true` today, but Photoshop, Illustrator and Figma don't need a discrete GPU, and a MacBook Air is a standard design-student laptop. With `true`, the advisor will never recommend an Apple silicon Mac to design students. **Recommendation:** change it to `false`. It's not changed in this migration because it would also need the same change in `seedData.js` (Quick Match).
2. **Apple silicon and `needsDiscreteGpu`.** Apple silicon Macs have no discrete GPU but run Premiere and After Effects well. **Recommendation:** treat `needsDiscreteGpu` as applying to Windows/Linux laptops only. An Apple silicon Mac satisfies it when `macos` is in `supportedOs`. This is a rule in the advisor's filter, not a schema change.
3. **Software that only some students in a category need** (Power BI in Data-Science-AI, SPSS in Business-Humanities, ArcGIS Pro for civil engineering and geography). **Recommendation:** keep these out of the hard filter and let the advisor warn about them when the student names the software.
4. **Community reviews use only the old 4 categories.** The Kongsi form can't yet tag a review as Architecture, Multimedia-Film, Health-Medicine or Data-Science-AI, so those categories will have no matching student reviews at first. Updating the Kongsi form is out of scope for this change.

## How to approve

Reply on the pull request with "approved", or list changes. The migration in
`migrations/` writes exactly the table above.
