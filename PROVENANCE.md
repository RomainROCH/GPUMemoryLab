# Provenance and prior work

## Evidence at the audited revision

Audit base: [`1f9596affb525d2d9b8624234b52fc35e1d1ac5f`](https://github.com/RomainROCH/GPUMemoryLab/tree/1f9596affb525d2d9b8624234b52fc35e1d1ac5f).
Git recorded 44 regular UTF-8 files across eight commits at that revision.
The audit checked the tracked tree, introduction history, imports, input
formats and the links between the published results and their producers.

| Material | Verified in the tree or reproduced | Declaration and remaining uncertainty |
|---|---|---|
| 17 Python files and `native/warp_overlap.cpp` | Python imports resolve to tracked modules or the CPython 3.12 standard library. The C++ file includes C/C++ library and Windows SDK headers, uses DXGI and D3D12, and links system libraries. The tree contains no vendored packages, compiled artifacts, submodules or package manifests. | Project source is declared original by the existing record. Git tracks its publication and changes. The audit cannot reconstruct work before the first commit or establish rights from Git metadata alone. |
| Five JSON examples | All parse as JSON. The files encode logical queues, memory operations, hexadecimal payloads and expected observations. The committed CPU tests passed. | The original record declares the test inputs synthetic. The file format and values provide checkable evidence of the fixture design. |
| Ten generated results | Producer code, commands and scope are recorded in the associated reports. The finite oracle campaign was regenerated on CPU and its JSON matched the tracked report semantically. The native lifetime report records baseline, source and binary digests. | CPU timing and GPU observations remain historical measurements tied to their documented environments. This audit did not reproduce timings or rerun native tests. Links to the reports appear below. |
| Nine Markdown files, `.gitignore` and `LICENSE` | The tree contains the original MIT notice and links to public technical material. Cited API projects and suites are context for understanding behavior and prior coverage. | A link establishes the cited source. Any future import has its own license and attribution obligations. This review did not compare every file against all published code. |

Result families: [CPU samples](RESULTS.md), [trace reduction and WARP overlap](TRACE_VALIDATION.md),
[adapter matrix](ADAPTER_VALIDATION.md), [copy generation and placement](COPY_VALIDATION.md),
[state preflight](STATE_VALIDATION.md), [finite oracle](ORACLE_CAMPAIGN.md) and
[native lifetime](GENERATION_LIFETIME.md).

## Check a contribution

Run the following from the repository root with Python 3.12 and uv.
REUSE 6.3.0 is a development tool. The encoding extra is needed for this
Windows setup. No tool or tool dependency is distributed with the lab.

```powershell
$tool = @('tool', 'run', '--python', '3.12', '--from', 'reuse[charset-normalizer]==6.3.0', 'reuse')
$report = uv @tool lint --json
if ($LASTEXITCODE -ne 0) { throw 'REUSE metadata check failed' }
$licenses = @(($report | ConvertFrom-Json).summary.used_licenses)
if ($licenses.Count -ne 1 -or $licenses[0] -cne 'MIT') {
    throw 'License set requires project review'
}
python -B -m unittest -q
```

[REUSE 3.3](https://reuse.software/spec-3.3/) checks for associated license
texts and per-file metadata. `REUSE.toml` lists the reviewed files explicitly
and uses the project copyright already in [LICENSE](LICENSE). Its fallback
precedence lets an inline declaration take priority. Review a new file
before extending the list, or use its accurate inline metadata or a sidecar.
A rename of a listed file needs a path update. The separate
[canonical SPDX MIT text](LICENSES/MIT.txt) supports the REUSE layout.
The root license carries the existing project notice.

The test on the reported license set demonstrates an MIT-only control for
the current inventory. It sends other declared licenses to review, including
licenses that may be compatible with MIT in a different distribution
context. The test does not determine legal compatibility. SPDX supplies
standard identifiers and expressions. Export an inventory with
`uv @tool spdx` when needed. The experiment exported SPDX 2.1, and no
generated inventory needs to be maintained in Git. [SPDX licensing information](https://spdx.dev/learn/handling-license-info/)

For a new or materially changed file, review the exact Git diff, including
renames, binaries, lockfiles, generated files and documentation examples.
Record the origin of changed content. For an import, retain the source URL
and immutable revision or hash, the applicable notice and license, and the
reader's ability to trace transformations from that source. For generated
results, record input revisions and the command or generator. Check whether
the terms permit the intended use and distribution, and ask for evidence
before accepting an unresolved origin. Review an existing path even when
its metadata is unchanged.

## REUSE experiment

The baseline lint reported 0 of 43 covered files with copyright information and
1 with licensing information. The candidate reported 43 of 43 for both. The
root `LICENSE` is excluded by the REUSE specification. Five warm Windows
runs, including process startup and JSON output, took 3.662, 2.972, 3.045,
2.783 and 3.453 seconds, with a median of 3.045 seconds. Installation time
is excluded. The candidate passed the same 63 CPU tests as the base.

Each case below changed an isolated export of the same candidate, then
restored it. For a local reproduction, add a small fictional Python file
and apply the indicated header with `reuse annotate`, or edit the header to
remove a field. For the GPL case, also run `reuse download GPL-3.0-only`
in that disposable tree. The fixture content is synthetic in every case.

| Isolated change | REUSE lint | MIT-only check | Interpretation |
|---|---|---|---|
| New file with valid MIT header and fictional attribution | Pass | Pass | A complete declaration is accepted. |
| New file without metadata | Reject | Reject | The explicit path list does not cover new files. |
| MIT header with copyright field removed | Reject | Reject | Missing attribution metadata detected. |
| Replace MIT with `Invalid-Training-License` | Reject | Reject | The license text for the invalid label is missing. |
| Complete GPL-3.0-only declaration and license text | Pass | Reject | Valid documentation alone does not meet the project rule. |
| Simulated unauthorized input with a complete MIT header | Pass | Pass | Both controls miss a plausible but false declaration. |
| Rename an existing file without updating its path | Reject | Reject | Benign rename requires a metadata edit. The rejection does not establish a rights problem. |
| Append a fictional marker to an already annotated path | Pass | Pass | Prior path approval does not apply to changed content. |

The controls caught all three intentionally incomplete or invalid declarations,
and the MIT rule caught the one complete declaration outside policy. Both
controls missed the two simulated unauthorized-content cases. These counts
describe the fixtures and do not estimate field performance.

## Adoption

For a small independent project, start with the existing license and notices,
explicit REUSE annotations, a short review rule for changed content and
reproducible recipes for generated outputs. This adds one annotation update
when adding or renaming a listed path, unless the file carries its own
metadata. It needs no new scanner or runtime dependency.

At higher contribution volume, a repository can require the same check and
a source-aware review on the exact proposed commit. Dependency Review can
enforce a license policy for dependency changes visible to the dependency
graph. It does not check the origin of arbitrary added files. A text scanner
can help triage known notices in imported trees, with human review of
matches and omissions. GPUMemoryLab currently has no dependency manifests
or provenance CI workflow. A DCO sign-off is a contributor's personal
certification under the published terms. It is not a scanner result or a
signature that tooling should add on their behalf. No sign-offs were created
for this audit.
[GitHub review controls](https://docs.github.com/en/pull-requests/reference/managing-and-standardizing-pull-requests) Â·
[Dependency Review Action](https://github.com/actions/dependency-review-action) Â·
[Developer Certificate of Origin](https://developercertificate.org/)

## Original declaration (2026-11-30)

 All GPUMemoryLab code, the trace and generated
data are original for this repository. The CPU lab uses the
installed CPython 3.12.10 standard library under the [Python license](https://docs.python.org/3.12/license.html).
CPython is used as an interpreter, with no runtime files vendored. The
hexadecimal payloads, sizes, indices and pseudorandom seeds were created for
these tests. The raw performance files were generated by the committed
benchmark. The new materials are offered under the [MIT license](LICENSE).
The following sources provided technical context. Their licenses continue to
apply to their own materials.

## Public specifications and existing validation

| Source | What it already provides |
|---|---|
| [Microsoft queue wait](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12commandqueue-wait) and [multi-engine synchronization](https://learn.microsoft.com/en-us/windows/win32/direct3d12/user-mode-heap-synchronization) | Documented GPU-side wait behavior and fence-based producer/consumer synchronization. |
| [Vulkan sparse memory](https://docs.vulkan.org/spec/latest/chapters/sparsemem.html) and [synchronization](https://docs.vulkan.org/spec/latest/chapters/synchronization.html) | Explicit ordering for sparse binds and use, plus the API's visibility model. GPUMemoryLab's capture rule is its own contract. |
| [DirectX Graphics Samples memory management](https://github.com/microsoft/DirectX-Graphics-Samples/blob/master/TechniqueDemos/D3D12MemoryManagement/readme.md) and [residency library](https://github.com/microsoft/DirectX-Graphics-Samples/blob/master/Libraries/D3DX12Residency/readme.md) | Native D3D12 examples for resource management and residency. |
| [Khronos CTS releases](https://github.com/KhronosGroup/VK-GL-CTS/releases) and [Mesa CI](https://docs.mesa3d.org/ci/) | API-specific sparse binding, residency, alias and synchronization coverage. CTS repository license is Apache-2.0. |
| [vkd3d-proton sparse tests](https://github.com/HansKristian-Work/vkd3d-proton/blob/master/tests/d3d12_sparse.c) and [license](https://github.com/HansKristian-Work/vkd3d-proton/blob/master/COPYING) | Game-independent D3D12 sparse tests in the VKD3D family. WineHQ advertises VKD3D 2.1. Its GitLab viewer returned an access denial during this audit, limiting direct review of upstream tests. |
| [PIX allocation history](https://learn.microsoft.com/en-us/windows/pix/directx-dump-files/analyze-dump-files-in-pix), [GFXReconstruct](https://github.com/LunarG/gfxreconstruct), [Vulkan synchronization validation](https://vulkan.lunarg.com/doc/view/1.4.335.1/mac/antora/guide/latest/development_tools.html) | Native allocation history, capture/replay and API hazard diagnosis. |

A bounded review found native conformance tests, trace tools and projects with
overlapping coverage. The lab contributes a portable, CPU-only fixture and
oracle that connect byte ranges to a mapping, backing generation, last writer
and blocked queue. Validation covers local CPU replay.


## Distribution scope

The delivery contains original CPU model code, synthetic data, output
measurements and references to public specifications and descriptions. It uses
no decompilation, protection bypass, third-party code extraction, confidential
SDK or leaked content. The default license applies to the original delivery.
An integration retains relevant notices and independently checks the receiving
project's license obligations.

- **Lawfulness and copyright.** The activity here is local development using
  documented concepts and invented data. It does not rely on statutory
  decompilation exceptions. The EU rules for observation, reproduction and
  interoperability differ, and publication of third-party materials would
  require its own justification. [Directive 2009/24/EC, articles 4–6](https://eur-lex.europa.eu/legal-content/FR/TXT/?uri=CELEX:32009L0024)
- **Contract and indirect liability.** There is no proprietary program input or
  access to a confidential service in this model. Any future adapter or message
  aimed at a specific project needs its own terms and purpose check.
- **Patents and licenses.** MIT permits reuse of the original materials under
  its notice conditions. It offers no express patent grant. Patent clearance
  has not been performed. [MIT text](https://opensource.org/license/mit)
- **Disputes and platform risk.** The source and data records support a
  provenance review if questions arise. They do not determine the outcome of a
  notice, a dispute, a repository removal or account action.
