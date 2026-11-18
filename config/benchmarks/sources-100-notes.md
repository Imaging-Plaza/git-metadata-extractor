# One-hundred-repository sources benchmark

[sources-100.json](sources-100.json) extends [sources-20.json](sources-20.json)
to exactly **100 repositories and 300 positive repository-identity facts**.
The original 20 cases, including their IDs, URLs, ordering and expected facts,
are preserved unchanged as the first 20 entries. This is a benchmark input
corpus, not a semantic gold standard or a report of completed extractions.

The associated local run uses snapshot mode, rule-based and hybrid runtimes,
four concurrent extraction containers and two agents per extraction, with a
600-second deadline per trial. The hybrid model is `openai/gpt-oss-120b` on the
configured RCP endpoint. Its frozen profiles, image identities and source
registry hashes are recorded in
`data/benchmarks/sources-100-20261117/execution.json`; progressive results and
review flags are in that directory's `analysis/` subsection. Successful schema
validation is reported separately from missing enrichment and failed lookups.

The bounded citation evidence probe checks root `CITATION.cff` files separately:
32 files were parsed, 68 were absent, and 14 scholarly DOI declarations across
13 repositories were retained for review. Software/dataset DOIs are not treated
as scholarly article requirements. Missing root files do not imply missing
citations elsewhere; the semantic spot review also checks saved README evidence.

## Completed local run: 2026-11-17 to 2026-11-18

All **200 planned attempts** finished, one per repository and runtime, without
retries. The run lasted from 22:49:49 to 02:52:22 UTC. GitHub collection was
live; scholarly providers used strict snapshot mode. Matrix verification found
100 unique repositories, exactly one start per case/runtime pair, 180 unique
completed run IDs, and no pipeline-cache hits.

| Runtime | Completed | Timed out | Successful median | Successful p95 |
| --- | ---: | ---: | ---: | ---: |
| Rule-based | 100/100 | 0 | 180.1 s | 250.1 s |
| Hybrid | 80/100 | 20 | 343.0 s | 520.7 s |

Timeouts used the 600-second deadline and are excluded from successful latency
statistics. Among the 80 completed pairs, the median per-case hybrid/rule-based
ratio was 2.1 and the median additional elapsed time was 153.1 seconds. These
are observations from one repetition, not a causal speedup measurement. Shared
source caches warmed across the run; a host-launcher restart preserved active
Docker results but required a source-service restart, resetting its cache.

All 180 completed canonical and substrate graphs passed offline SHACL checks.
All 525 recorded run-to-snapshot-to-upstream chains resolved, and all 540
repository-identity fact checks on completed outputs matched. These checks do
not establish factual correctness or completeness. In particular:

- Nine outputs contain explicit identity collisions. Hybrid can duplicate
  organizations with the same ROR or GitHub identity; CRAN is represented as
  both organization and person in both modes.
- Intermediate validation excluded 59 hybrid Person records for identifier
  formatting: 27 bare GitHub handles in URL fields and 32 doubled ORCID URL
  prefixes. The 1,596 excluded organization records were identifier-free UUID
  stubs; none was a ROR-identified organization.
- Citation enrichment remains incomplete. The supplemental audit of all 32
  saved CFF files distinguishes preferred articles, optional references and
  ambiguous identifiers. None of the 16 rule-based or 12 completed-hybrid
  preferred-article opportunities had a matching article entity. Their root
  citation links were retained in 13/16 and 9/12 cases respectively. README
  review found additional omissions. Missing article descriptions and missing
  citation links are different findings.
- Linux produces 27 people and 25 contributions in both modes, but explicitly
  reports incomplete recent-commit sampling. Its primary language is absent.
  These counts are not lifetime contributor coverage.
- Both Go runs retain two DOI-derived retrieval-source URIs with unescaped
  angle brackets. They are provenance records, not article assertions about
  Go. Their encoding needs correction even though the SHACL checks pass.

The immutable GME image was built for application revision `c8af28f`; sources
was pinned to `5b5a68d1d5b0b03f4639594f08661fc2f05e27ee`. Exact image IDs,
input hashes, storage identities, recovery details and failed cases remain in
`data/benchmarks/sources-100-20261117/`. The local `analysis/overview.md` links
the structural, timing, diagnostic, citation and semantic-review reports.
Raw results and local audit artifacts are intentionally ignored by Git.

The corpus and results were kept on `feat/2026-11-refactor`; this benchmark did
not change production behavior. The next corrections should address identifier
normalization after refinement, identity consolidation, citation preservation,
provenance URI encoding, and retaining partial observations when an extraction
times out.

## Verification and reproducibility

All 100 repositories returned HTTP 200 to authenticated, read-only
`GET https://api.github.com/repos/{owner}/{repository}` requests executed
inside Docker on **2026-11-17, 22:48:15 through 22:48:39 UTC**.
Canonical URLs, names and handles come from those responses. The generated
records were validated with the existing `BenchmarkCase` Pydantic model.
Credentials were passed by environment variable name and are absent from the
saved evidence. These GitHub requests verify live repository identities; they
do not query scholarly providers or bypass snapshot-mode scholarly isolation.

Local evidence lives under
`data/benchmarks/sources-100-20261117/preflight/`:

- `github-repositories.json` and one JSON file per repository record the API
  endpoint, resolved endpoint, HTTP status, observation timestamp, ETag,
  canonical identity, owner type, primary language, size, and archived state.
- `corpus-validation.json` records uniqueness, preservation of the original
  20 cases, schema validation, counts, redirects and SHA-256 hashes.
- `selection-table.md` records the selection metadata reproduced below.

The Docker-only generator is retained locally at
`.staging/benchmark-100/corpus_probe.py`. Its successful response files are
reused on rerun, preserving this preflight observation rather than claiming
to refresh live metadata. A new preflight needs a new evidence directory.
These ignored local artifacts are not prerequisites for consuming the checked-in
corpus. API evidence links below are live and may change.

Corpus SHA-256:
`0620b21c4a9ce49b499397344ced5c63d9c7e932c4b6701c65980776a75cce1f`.
Original 20-case file SHA-256:
`0e456837fdd574339be89daae305de593fc35463e21bea82b012ee321de47cc2`.

Canonical spelling/ownership changes discovered in new candidates were applied:
`ligo-cbc/pycbc` resolved to `gwastro/pycbc`, `NCAR/cesm` to `NCAR/CESM`,
and `facebook/react` to `react/react`. An initial `haskell/ghc` candidate
returned 404; `ghc/ghc` was independently requested and verified instead.
No original case required a canonical-identity change.

## Coverage and selection bias

The 80 additions comprise ten projects in each of eight purposive categories:
numerics/statistics; astronomy/cosmology; biology/genomics; earth/climate/
geospatial; physics/chemistry/materials; neuroscience/imaging/vision;
developer infrastructure; and large platforms/languages/automatic
differentiation. Category assignments describe selection intent, not scored
discipline assertions. The last category combines large multi-component
projects such as TensorFlow, PyTorch and VS Code with language implementations
and a narrower Julia differentiation library; repository size is not a claim
about its number of packages or extraction cost.

The complete sample has **84 organization-owned and 16 user-owned** repositories,
**2 archived** repositories, and **4 small / 51 medium / 45 large** repositories.
Size buckets use GitHub's reported repository-storage KB: small <1,000,
medium 1,000-99,999, large >=100,000. Both archived cases and all four small
cases come from the preserved baseline. The expansion deliberately adds breadth
among established projects and large stress cases; it does not balance sizes
or archive status. Owner account type does not establish the number or
institutional affiliations of maintainers.

GitHub reports 18 distinct nonempty primary-language labels: Python (42),
C++ (14), C (8), Julia (5), Fortran/Rust/Go (4 each), TypeScript (3),
R/HTML/Haskell/Vim Script (2 each), and Jupyter Notebook/Scala/Java/Groovy/
JavaScript/Elixir (1 each); two repositories have no primary-language label.
These labels do not enumerate all languages used by a project. HTML-dominated
documentation/specification repositories are intentional metadata edge cases.

This is a convenience sample with substantial English-language, scientific
Python, established open-source organization, and large-project bias. The
preserved first ten cases additionally emphasize Swiss institutions and topics.
It is not a random or population-representative GitHub sample, and does not
establish coverage of non-GitHub, private, empty, deleted or newly created
repositories. Public existence does not imply presence in the installed
scholarly snapshots. Compare source coverage separately from extraction quality.

## Expected facts and interpretation

Every case follows the existing schema: `id`, `source_url`, `expected_facts`;
each expected fact contains `subject`, `predicate`, `value`. Stable case IDs
derive from the canonical handle lowercased with `/` replaced by `--`.
Preserved baseline IDs are not regenerated. Each subject is the canonical
GitHub URL, with these three facts:

- `@type = schema:SoftwareSourceCode`, the repository output contract.
- `schema:name`, the verified GitHub repository name.
- `pulse:repositoryHandle`, the verified bare `owner/repository` spelling.

No mutable star counts, descriptions, licenses, languages, dates, or inferred
authors, DOI, ROR, ORCID, disciplines or affiliations are scored. No rich
expected facts were introduced without independently reviewed evidence.
**A 100% expected-fact score means repository identity retention only.** It does
not establish publication/affiliation accuracy, precision, or absence of
hallucinations. Extra unsupported entities can coexist with all 300 matches.
SHACL conformance likewise establishes structural validity, not factual truth.

Retain the baseline's affiliation and citation challenge projects for separate
manual review: `epfl-lcsb--etfl`, `ethz-asl--kalibr`,
`ethz-adrl--control-toolbox`, `martibosch--lausanne-heat-islands`,
`lab-cosmo--pet-mad`, `cbfinn--maml`, and `cheng-zhao--fcfc`.
Institution-like handles are not ROR evidence. A README paper mention or
dependency citation is not automatically a publication about this repository.
The archived `lab-cosmo/pet-mad` must remain distinct from its successor; see
the [original README verification and cautions](sources-20-notes.md).
Infrastructure controls, especially `octocat--hello-world`,
`madler--zlib`, `jqlang--jq`, `torvalds--linux`, and `google--brotli`,
remain useful for reviewing over-attribution, without asserting that these
projects have no research users or related papers.

For paired rule-based/hybrid comparisons, keep URLs, case IDs, source snapshot
identities, fan-out bounds and cache policies fixed. Retain all failures,
timeouts and empty retrievals in the 200-trial denominator. Report identity
recall, structural validation, execution cost, model usage, and the separately
reviewed correctness of affiliations/publications as different measures.
Successful zero-result scholarly queries are not failed requests and are not
evidence that a real-world affiliation or publication does not exist.

## Per-repository selection evidence

The first 20 rows inherit the detailed rationales in
[sources-20-notes.md](sources-20-notes.md); their metadata below was reobserved
for this preflight. Subsequent rows identify the expansion category. Size and
state describe the API response at observation time, not permanent properties.

| Case ID | GitHub API evidence | Selection category | Owner type | Primary language | Size KB | State |
|---|---|---|---|---|---:|---|
| `sdsc-ordes--gimie` | [sdsc-ordes/gimie](https://api.github.com/repos/sdsc-ordes/gimie) | Preserved 20-case baseline | Organization | Python | 3,283 | Active |
| `imaging-plaza--git-metadata-extractor` | [Imaging-Plaza/git-metadata-extractor](https://api.github.com/repos/Imaging-Plaza/git-metadata-extractor) | Preserved 20-case baseline | Organization | Python | 10,858 | Active |
| `epfl-lcsb--etfl` | [EPFL-LCSB/etfl](https://api.github.com/repos/EPFL-LCSB/etfl) | Preserved 20-case baseline | Organization | Python | 16,962 | Active |
| `bluebrain--snap` | [BlueBrain/snap](https://api.github.com/repos/BlueBrain/snap) | Preserved 20-case baseline | Organization | Python | 3,018 | Archived |
| `ethz-asl--kalibr` | [ethz-asl/kalibr](https://api.github.com/repos/ethz-asl/kalibr) | Preserved 20-case baseline | Organization | C++ | 3,575 | Active |
| `ethz-adrl--control-toolbox` | [ethz-adrl/control-toolbox](https://api.github.com/repos/ethz-adrl/control-toolbox) | Preserved 20-case baseline | Organization | C++ | 14,413 | Active |
| `swissdatasciencecenter--renku` | [SwissDataScienceCenter/renku](https://api.github.com/repos/SwissDataScienceCenter/renku) | Preserved 20-case baseline | Organization | TypeScript | 104,812 | Active |
| `martibosch--lausanne-heat-islands` | [martibosch/lausanne-heat-islands](https://api.github.com/repos/martibosch/lausanne-heat-islands) | Preserved 20-case baseline | User | Jupyter Notebook | 3,790 | Active |
| `epfl-lara--inox` | [epfl-lara/inox](https://api.github.com/repos/epfl-lara/inox) | Preserved 20-case baseline | Organization | Scala | 550,322 | Active |
| `lab-cosmo--pet-mad` | [lab-cosmo/pet-mad](https://api.github.com/repos/lab-cosmo/pet-mad) | Preserved 20-case baseline | Organization | Python | 293 | Archived |
| `astropy--astropy` | [astropy/astropy](https://api.github.com/repos/astropy/astropy) | Preserved 20-case baseline | Organization | Python | 189,978 | Active |
| `scipy--scipy` | [scipy/scipy](https://api.github.com/repos/scipy/scipy) | Preserved 20-case baseline | Organization | Python | 209,597 | Active |
| `antsx--ants` | [ANTsX/ANTs](https://api.github.com/repos/ANTsX/ANTs) | Preserved 20-case baseline | Organization | C++ | 279,335 | Active |
| `cbfinn--maml` | [cbfinn/maml](https://api.github.com/repos/cbfinn/maml) | Preserved 20-case baseline | User | Python | 572 | Active |
| `cheng-zhao--fcfc` | [cheng-zhao/FCFC](https://api.github.com/repos/cheng-zhao/FCFC) | Preserved 20-case baseline | User | C | 315 | Active |
| `madler--zlib` | [madler/zlib](https://api.github.com/repos/madler/zlib) | Preserved 20-case baseline | User | C | 5,335 | Active |
| `jqlang--jq` | [jqlang/jq](https://api.github.com/repos/jqlang/jq) | Preserved 20-case baseline | Organization | C | 8,124 | Active |
| `torvalds--linux` | [torvalds/linux](https://api.github.com/repos/torvalds/linux) | Preserved 20-case baseline | User | C | 6,470,628 | Active |
| `octocat--hello-world` | [octocat/Hello-World](https://api.github.com/repos/octocat/Hello-World) | Preserved 20-case baseline | User | Unspecified | 1 | Active |
| `google--brotli` | [google/brotli](https://api.github.com/repos/google/brotli) | Preserved 20-case baseline | Organization | TypeScript | 42,868 | Active |
| `numpy--numpy` | [numpy/numpy](https://api.github.com/repos/numpy/numpy) | Numerics and statistics | Organization | Python | 187,360 | Active |
| `pandas-dev--pandas` | [pandas-dev/pandas](https://api.github.com/repos/pandas-dev/pandas) | Numerics and statistics | Organization | Python | 426,546 | Active |
| `sympy--sympy` | [sympy/sympy](https://api.github.com/repos/sympy/sympy) | Numerics and statistics | Organization | Python | 197,883 | Active |
| `scikit-learn--scikit-learn` | [scikit-learn/scikit-learn](https://api.github.com/repos/scikit-learn/scikit-learn) | Numerics and statistics | Organization | Python | 188,034 | Active |
| `statsmodels--statsmodels` | [statsmodels/statsmodels](https://api.github.com/repos/statsmodels/statsmodels) | Numerics and statistics | Organization | Python | 70,820 | Active |
| `julialang--julia` | [JuliaLang/julia](https://api.github.com/repos/JuliaLang/julia) | Numerics and statistics | Organization | Julia | 400,210 | Active |
| `juliastats--distributions.jl` | [JuliaStats/Distributions.jl](https://api.github.com/repos/JuliaStats/Distributions.jl) | Numerics and statistics | Organization | Julia | 18,044 | Active |
| `sciml--differentialequations.jl` | [SciML/DifferentialEquations.jl](https://api.github.com/repos/SciML/DifferentialEquations.jl) | Numerics and statistics | Organization | Julia | 177,578 | Active |
| `stan-dev--stan` | [stan-dev/stan](https://api.github.com/repos/stan-dev/stan) | Numerics and statistics | Organization | C++ | 285,109 | Active |
| `cran--lme4` | [cran/lme4](https://api.github.com/repos/cran/lme4) | Numerics and statistics | Organization | R | 38,442 | Active |
| `astropy--photutils` | [astropy/photutils](https://api.github.com/repos/astropy/photutils) | Astronomy and cosmology | Organization | Python | 32,560 | Active |
| `sunpy--sunpy` | [sunpy/sunpy](https://api.github.com/repos/sunpy/sunpy) | Astronomy and cosmology | Organization | Python | 73,877 | Active |
| `yt-project--yt` | [yt-project/yt](https://api.github.com/repos/yt-project/yt) | Astronomy and cosmology | Organization | Python | 414,910 | Active |
| `gammapy--gammapy` | [gammapy/gammapy](https://api.github.com/repos/gammapy/gammapy) | Astronomy and cosmology | Organization | Python | 57,648 | Active |
| `cmbant--camb` | [cmbant/CAMB](https://api.github.com/repos/cmbant/CAMB) | Astronomy and cosmology | User | Fortran | 176,417 | Active |
| `cmbant--cosmomc` | [cmbant/CosmoMC](https://api.github.com/repos/cmbant/CosmoMC) | Astronomy and cosmology | User | HTML | 148,435 | Active |
| `healpy--healpy` | [healpy/healpy](https://api.github.com/repos/healpy/healpy) | Astronomy and cosmology | Organization | Python | 32,622 | Active |
| `dfm--emcee` | [dfm/emcee](https://api.github.com/repos/dfm/emcee) | Astronomy and cosmology | User | Python | 34,308 | Active |
| `dfm--corner.py` | [dfm/corner.py](https://api.github.com/repos/dfm/corner.py) | Astronomy and cosmology | User | Python | 19,687 | Active |
| `gwastro--pycbc` | [gwastro/pycbc](https://api.github.com/repos/ligo-cbc/pycbc) | Astronomy and cosmology | Organization | Python | 76,160 | Active |
| `biopython--biopython` | [biopython/biopython](https://api.github.com/repos/biopython/biopython) | Biology and genomics | Organization | Python | 75,475 | Active |
| `scverse--scanpy` | [scverse/scanpy](https://api.github.com/repos/scverse/scanpy) | Biology and genomics | Organization | Python | 80,157 | Active |
| `satijalab--seurat` | [satijalab/seurat](https://api.github.com/repos/satijalab/seurat) | Biology and genomics | Organization | R | 96,543 | Active |
| `theislab--scvelo` | [theislab/scvelo](https://api.github.com/repos/theislab/scvelo) | Biology and genomics | Organization | Python | 48,797 | Active |
| `lh3--bwa` | [lh3/bwa](https://api.github.com/repos/lh3/bwa) | Biology and genomics | User | C | 1,764 | Active |
| `lh3--minimap2` | [lh3/minimap2](https://api.github.com/repos/lh3/minimap2) | Biology and genomics | User | C | 1,672 | Active |
| `samtools--samtools` | [samtools/samtools](https://api.github.com/repos/samtools/samtools) | Biology and genomics | Organization | C | 16,152 | Active |
| `broadinstitute--gatk` | [broadinstitute/gatk](https://api.github.com/repos/broadinstitute/gatk) | Biology and genomics | Organization | Java | 494,239 | Active |
| `nextflow-io--nextflow` | [nextflow-io/nextflow](https://api.github.com/repos/nextflow-io/nextflow) | Biology and genomics | Organization | Groovy | 78,815 | Active |
| `snakemake--snakemake` | [snakemake/snakemake](https://api.github.com/repos/snakemake/snakemake) | Biology and genomics | Organization | Python | 98,199 | Active |
| `pydata--xarray` | [pydata/xarray](https://api.github.com/repos/pydata/xarray) | Earth, climate and geospatial | Organization | Python | 56,738 | Active |
| `geopandas--geopandas` | [geopandas/geopandas](https://api.github.com/repos/geopandas/geopandas) | Earth, climate and geospatial | Organization | Python | 59,857 | Active |
| `osgeo--gdal` | [OSGeo/gdal](https://api.github.com/repos/OSGeo/gdal) | Earth, climate and geospatial | Organization | C++ | 494,671 | Active |
| `qgis--qgis` | [qgis/QGIS](https://api.github.com/repos/qgis/QGIS) | Earth, climate and geospatial | Organization | C++ | 5,680,128 | Active |
| `wrf-model--wrf` | [wrf-model/WRF](https://api.github.com/repos/wrf-model/WRF) | Earth, climate and geospatial | Organization | Fortran | 276,760 | Active |
| `unidata--netcdf-c` | [Unidata/netcdf-c](https://api.github.com/repos/Unidata/netcdf-c) | Earth, climate and geospatial | Organization | C | 70,318 | Active |
| `ncar--cesm` | [NCAR/CESM](https://api.github.com/repos/NCAR/cesm) | Earth, climate and geospatial | Organization | Unspecified | 2,407 | Active |
| `esmvalgroup--esmvaltool` | [ESMValGroup/ESMValTool](https://api.github.com/repos/ESMValGroup/ESMValTool) | Earth, climate and geospatial | Organization | Python | 269,518 | Active |
| `pyproj4--pyproj` | [pyproj4/pyproj](https://api.github.com/repos/pyproj4/pyproj) | Earth, climate and geospatial | Organization | Python | 29,726 | Active |
| `clima--oceananigans.jl` | [CliMA/Oceananigans.jl](https://api.github.com/repos/CliMA/Oceananigans.jl) | Earth, climate and geospatial | Organization | Julia | 64,493 | Active |
| `lammps--lammps` | [lammps/lammps](https://api.github.com/repos/lammps/lammps) | Physics, chemistry and materials | Organization | C++ | 916,297 | Active |
| `gromacs--gromacs` | [gromacs/gromacs](https://api.github.com/repos/gromacs/gromacs) | Physics, chemistry and materials | Organization | C++ | 445,321 | Active |
| `cp2k--cp2k` | [cp2k/cp2k](https://api.github.com/repos/cp2k/cp2k) | Physics, chemistry and materials | Organization | Fortran | 327,837 | Active |
| `qef--q-e` | [QEF/q-e](https://api.github.com/repos/QEF/q-e) | Physics, chemistry and materials | Organization | Fortran | 823,215 | Active |
| `deepmodeling--deepmd-kit` | [deepmodeling/deepmd-kit](https://api.github.com/repos/deepmodeling/deepmd-kit) | Physics, chemistry and materials | Organization | Python | 86,693 | Active |
| `materialsproject--pymatgen` | [materialsproject/pymatgen](https://api.github.com/repos/materialsproject/pymatgen) | Physics, chemistry and materials | Organization | Python | 982,257 | Active |
| `rdkit--rdkit` | [rdkit/rdkit](https://api.github.com/repos/rdkit/rdkit) | Physics, chemistry and materials | Organization | HTML | 222,762 | Active |
| `psi4--psi4` | [psi4/psi4](https://api.github.com/repos/psi4/psi4) | Physics, chemistry and materials | Organization | C++ | 149,351 | Active |
| `openmm--openmm` | [openmm/openmm](https://api.github.com/repos/openmm/openmm) | Physics, chemistry and materials | Organization | C++ | 129,926 | Active |
| `dealii--dealii` | [dealii/dealii](https://api.github.com/repos/dealii/dealii) | Physics, chemistry and materials | Organization | C++ | 402,903 | Active |
| `nipy--nibabel` | [nipy/nibabel](https://api.github.com/repos/nipy/nibabel) | Neuroscience, imaging and vision | Organization | Python | 24,559 | Active |
| `mne-tools--mne-python` | [mne-tools/mne-python](https://api.github.com/repos/mne-tools/mne-python) | Neuroscience, imaging and vision | Organization | Python | 174,916 | Active |
| `nilearn--nilearn` | [nilearn/nilearn](https://api.github.com/repos/nilearn/nilearn) | Neuroscience, imaging and vision | Organization | Python | 142,605 | Active |
| `bids-standard--bids-specification` | [bids-standard/bids-specification](https://api.github.com/repos/bids-standard/bids-specification) | Neuroscience, imaging and vision | Organization | Python | 22,720 | Active |
| `mic-dkfz--nnunet` | [MIC-DKFZ/nnUNet](https://api.github.com/repos/MIC-DKFZ/nnUNet) | Neuroscience, imaging and vision | Organization | Python | 10,086 | Active |
| `deeplabcut--deeplabcut` | [DeepLabCut/DeepLabCut](https://api.github.com/repos/DeepLabCut/DeepLabCut) | Neuroscience, imaging and vision | Organization | Python | 269,344 | Active |
| `scikit-image--scikit-image` | [scikit-image/scikit-image](https://api.github.com/repos/scikit-image/scikit-image) | Neuroscience, imaging and vision | Organization | Python | 83,606 | Active |
| `napari--napari` | [napari/napari](https://api.github.com/repos/napari/napari) | Neuroscience, imaging and vision | Organization | Python | 92,257 | Active |
| `facebookresearch--detectron2` | [facebookresearch/detectron2](https://api.github.com/repos/facebookresearch/detectron2) | Neuroscience, imaging and vision | Organization | Python | 6,994 | Active |
| `bvlc--caffe` | [BVLC/caffe](https://api.github.com/repos/BVLC/caffe) | Neuroscience, imaging and vision | Organization | C++ | 76,170 | Active |
| `burntsushi--ripgrep` | [BurntSushi/ripgrep](https://api.github.com/repos/BurntSushi/ripgrep) | Developer tools and infrastructure | User | Rust | 5,715 | Active |
| `sharkdp--fd` | [sharkdp/fd](https://api.github.com/repos/sharkdp/fd) | Developer tools and infrastructure | User | Rust | 2,657 | Active |
| `junegunn--fzf` | [junegunn/fzf](https://api.github.com/repos/junegunn/fzf) | Developer tools and infrastructure | User | Go | 8,640 | Active |
| `jgm--pandoc` | [jgm/pandoc](https://api.github.com/repos/jgm/pandoc) | Developer tools and infrastructure | User | Haskell | 76,080 | Active |
| `neovim--neovim` | [neovim/neovim](https://api.github.com/repos/neovim/neovim) | Developer tools and infrastructure | Organization | Vim Script | 408,543 | Active |
| `nushell--nushell` | [nushell/nushell](https://api.github.com/repos/nushell/nushell) | Developer tools and infrastructure | Organization | Rust | 73,561 | Active |
| `vim--vim` | [vim/vim](https://api.github.com/repos/vim/vim) | Developer tools and infrastructure | Organization | Vim Script | 245,276 | Active |
| `cli--cli` | [cli/cli](https://api.github.com/repos/cli/cli) | Developer tools and infrastructure | Organization | Go | 83,678 | Active |
| `hashicorp--terraform` | [hashicorp/terraform](https://api.github.com/repos/hashicorp/terraform) | Developer tools and infrastructure | Organization | Go | 362,401 | Active |
| `apache--arrow` | [apache/arrow](https://api.github.com/repos/apache/arrow) | Developer tools and infrastructure | Organization | C++ | 237,682 | Active |
| `tensorflow--tensorflow` | [tensorflow/tensorflow](https://api.github.com/repos/tensorflow/tensorflow) | Large platforms, languages and automatic differentiation | Organization | C++ | 1,438,487 | Active |
| `pytorch--pytorch` | [pytorch/pytorch](https://api.github.com/repos/pytorch/pytorch) | Large platforms, languages and automatic differentiation | Organization | Python | 1,719,342 | Active |
| `huggingface--transformers` | [huggingface/transformers](https://api.github.com/repos/huggingface/transformers) | Large platforms, languages and automatic differentiation | Organization | Python | 567,651 | Active |
| `react--react` | [react/react](https://api.github.com/repos/facebook/react) | Large platforms, languages and automatic differentiation | Organization | JavaScript | 1,149,861 | Active |
| `microsoft--vscode` | [microsoft/vscode](https://api.github.com/repos/microsoft/vscode) | Large platforms, languages and automatic differentiation | Organization | TypeScript | 1,770,423 | Active |
| `rust-lang--rust` | [rust-lang/rust](https://api.github.com/repos/rust-lang/rust) | Large platforms, languages and automatic differentiation | Organization | Rust | 1,052,191 | Active |
| `golang--go` | [golang/go](https://api.github.com/repos/golang/go) | Large platforms, languages and automatic differentiation | Organization | Go | 470,690 | Active |
| `ghc--ghc` | [ghc/ghc](https://api.github.com/repos/ghc/ghc) | Large platforms, languages and automatic differentiation | Organization | Haskell | 548,324 | Active |
| `elixir-lang--elixir` | [elixir-lang/elixir](https://api.github.com/repos/elixir-lang/elixir) | Large platforms, languages and automatic differentiation | Organization | Elixir | 73,578 | Active |
| `juliadiff--forwarddiff.jl` | [JuliaDiff/ForwardDiff.jl](https://api.github.com/repos/JuliaDiff/ForwardDiff.jl) | Large platforms, languages and automatic differentiation | Organization | Julia | 5,003 | Active |
