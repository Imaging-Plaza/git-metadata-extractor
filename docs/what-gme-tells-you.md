# What GME tells you: a worked example

Give the Git Metadata Extractor (GME) the address of a GitHub repository, a
GitHub user or a GitHub organization. It reads public sources (GitHub, ORCID,
ROR, Infoscience and the open-pulse-sources indexes) and answers with a
description of:

- the **software**: what it is, its license, its languages, how popular it is;
- the **people** behind it, and the accounts they use on each website;
- the **organizations** they belong to, and how those organizations fit together;
- **who did what**: who wrote the code, and roughly how much each person did;
- the **papers** connected to the software, and where they were published.

This page follows one made-up example from start to finish. It then explains
every field the Open Pulse ontology defines for this answer, in plain words.
You do not need to know programming or the Semantic Web to read it.

!!! note "The example is invented"
    The lab, the repository and both people are fictional, and the two GitHub
    usernames belonged to no account when this page was written. Josiah
    Carberry is the fictional researcher that ORCID keeps for examples, and
    `0000-0002-1825-0097` is his official test ORCID iD. `10.5555` is the DOI
    prefix Crossref reserves for tests. The only real thing is EPFL, a public
    institution, under its real ROR identifier. The example below passes the
    same ontology checks GME applies to real answers, and a test keeps it that
    way.

## The story in one picture

The *Example Imaging Lab* is a lab at EPFL. On GitHub it publishes
**cell-counter**, a small Python tool that counts cells in microscope images.
Josiah Carberry, a postdoc at EPFL, wrote most of it. Sam Rivera, a research
software engineer who worked at the lab until 2024, wrote the rest. Together
they published a paper about the tool, which is also recorded in EPFL's
publication archive, Infoscience.

Ask GME about `https://github.com/example-imaging-lab/cell-counter` and this
is what it puts together:

```mermaid
flowchart LR
    repo["💾 cell-counter<br/>(software repository)"]
    lab["🏛️ Example Imaging Lab<br/>(organization)"]
    epfl["🎓 EPFL<br/>(organization)"]
    josiah["👤 Josiah Carberry<br/>(person)"]
    sam["👤 Sam Rivera<br/>(person)"]
    paper["📄 Counting cells in crowded<br/>microscope images (article)"]
    deposit["🗄️ Infoscience record<br/>(deposit)"]
    jgh["GitHub account<br/>jcarberry-demo"]
    sgh["GitHub account<br/>sam-rivera-demo"]
    lgh["GitHub account<br/>example-imaging-lab"]

    lab -- owns --> repo
    lab -- is a unit of --> epfl
    josiah -- "wrote 212 commits" --> repo
    sam -- "wrote 37 commits" --> repo
    josiah -- "works at (postdoc, since 2021)" --> epfl
    sam -- "worked at (RSE, 2022 to 2024)" --> lab
    josiah -- wrote --> paper
    sam -- wrote --> paper
    repo -- asks you to cite --> paper
    paper -- recorded as --> deposit
    josiah -. has account .-> jgh
    sam -. has account .-> sgh
    lab -. has account .-> lgh
```

Fourteen things in total: one repository, two people, two organizations, two
memberships (who works where), two contributions (who wrote how much of the
code), one article, one deposit (where the article was published), and three
accounts. The accounts are called *profiles*.

## How to read the answer

GME answers in [JSON-LD](https://json-ld.org/), a JSON format whose data can
be merged with data from other sources. You only need three ideas to read it:

1. **Everything is a node.** Each person, organization, repository and so on
   is one block in a list called `@graph`.
2. **`@id` is the node's name tag**, a web address that identifies it
   everywhere. GME uses the best identifier it can find: a person's ORCID iD
   page if they have one, otherwise their GitHub page. An organization's ROR
   page if it has one, otherwise its GitHub page. Things with no address of
   their own get a made-up name starting with `urn:pulse:` (profiles,
   deposits). Relationships are named after both ends joined by two
   underscores, `person__organization`.
3. **`@type` says what kind of thing it is, and links are just `@id`s.** When
   Josiah's node says `"pulse:hasContribution": [{"@id": "…"}]`, it points at
   the contribution node with that `@id` elsewhere in the list.

Field names have a prefix that tells you which vocabulary they come from:

| Prefix | Vocabulary | Used for |
|---|---|---|
| `schema:` | [schema.org](https://schema.org/), the vocabulary search engines read | names, authors, licenses, dates |
| `org:` | [W3C Organization Ontology](https://www.w3.org/TR/vocab-org/) | organizations, units and memberships |
| `time:` | [W3C Time Ontology](https://www.w3.org/TR/owl-time/) | start and end dates |
| `prov:` | [W3C Provenance Ontology](https://www.w3.org/TR/prov-o/) | where data came from and when |
| `pulse:` | the Open Pulse ontology itself | everything the others lack: profiles, contributions, stars |
| `wd:` | [Wikidata](https://www.wikidata.org/) | research disciplines |

## The full answer

This is what `/v2/extract` returns in its `output` field for the story above.
The real `@context`, which maps the prefixes to full web addresses, is about
400 lines long. It is shortened to `{ … }` here, and the nodes are reordered
to follow the story.

```json title="output"
{
  "@context": { … },
  "@graph": [
  {
    "@id": "https://github.com/example-imaging-lab/cell-counter",
    "@type": "schema:SoftwareSourceCode",
    "schema:name": "cell-counter",
    "schema:author": [
      {"@id": "https://orcid.org/0000-0002-1825-0097"},
      {"@id": "https://github.com/sam-rivera-demo"}
    ],
    "schema:license": {"@id": "https://spdx.org/licenses/BSD-3-Clause.html"},
    "schema:programmingLanguage": ["Python", "Jupyter Notebook"],
    "schema:dateCreated": "2023-03-14T09:30:00Z",
    "schema:citation": [{"@id": "https://doi.org/10.5555/cell-counter.2024"}],
    "pulse:describedBy": [{"@id": "https://doi.org/10.5555/cell-counter.2024"}],
    "pulse:ownedBy": {"@id": "https://github.com/example-imaging-lab"},
    "pulse:repositoryType": "pulse:Software",
    "pulse:discipline": ["wd:Q7141", "wd:Q844240"],
    "pulse:platform": "pulse:GitHub",
    "pulse:repositoryHandle": "example-imaging-lab/cell-counter",
    "pulse:repositoryStars": 42,
    "pulse:repositoryForks": 7
  },
  {
    "@id": "https://orcid.org/0000-0002-1825-0097",
    "@type": "schema:Person",
    "schema:name": "Josiah Carberry",
    "pulse:orcidIdentifier": ["0000-0002-1825-0097"],
    "pulse:hasProfile": [{"@id": "urn:pulse:profile:github:jcarberry-demo"}],
    "org:hasMembership": [
      {"@id": "https://orcid.org/0000-0002-1825-0097__https://ror.org/02s376052__e1988de9"}
    ],
    "pulse:hasContribution": [
      {"@id": "https://orcid.org/0000-0002-1825-0097__https://github.com/example-imaging-lab/cell-counter"}
    ],
    "pulse:hasAuthoredArticle": [{"@id": "https://doi.org/10.5555/cell-counter.2024"}]
  },
  {
    "@id": "https://github.com/sam-rivera-demo",
    "@type": "schema:Person",
    "schema:name": "Sam Rivera",
    "pulse:hasProfile": [{"@id": "urn:pulse:profile:github:sam-rivera-demo"}],
    "org:hasMembership": [
      {"@id": "https://github.com/sam-rivera-demo__https://github.com/example-imaging-lab__71516517"}
    ],
    "pulse:hasContribution": [
      {"@id": "https://github.com/sam-rivera-demo__https://github.com/example-imaging-lab/cell-counter"}
    ],
    "pulse:hasAuthoredArticle": [{"@id": "https://doi.org/10.5555/cell-counter.2024"}]
  },
  {
    "@id": "https://github.com/example-imaging-lab",
    "@type": "org:Organization",
    "schema:name": "Example Imaging Lab",
    "pulse:hasOrganizationProfile": [
      {"@id": "urn:pulse:org-profile:github:example-imaging-lab"}
    ],
    "org:unitOf": [{"@id": "https://ror.org/02s376052"}],
    "pulse:owns": [{"@id": "https://github.com/example-imaging-lab/cell-counter"}]
  },
  {
    "@id": "https://ror.org/02s376052",
    "@type": "org:Organization",
    "schema:name": "École Polytechnique Fédérale de Lausanne",
    "pulse:ror": ["https://ror.org/02s376052"],
    "pulse:organizationType": ["pulse:University"],
    "org:hasUnit": [{"@id": "https://github.com/example-imaging-lab"}]
  },
  {
    "@id": "https://orcid.org/0000-0002-1825-0097__https://ror.org/02s376052__e1988de9",
    "@type": "org:Membership",
    "org:organization": {"@id": "https://ror.org/02s376052"},
    "org:role": "Postdoctoral researcher",
    "time:hasBeginning": "2021-09-01"
  },
  {
    "@id": "https://github.com/sam-rivera-demo__https://github.com/example-imaging-lab__71516517",
    "@type": "org:Membership",
    "org:organization": {"@id": "https://github.com/example-imaging-lab"},
    "org:role": "Research software engineer",
    "time:hasBeginning": "2022-02-01",
    "time:hasEnd": "2024-08-31"
  },
  {
    "@id": "https://orcid.org/0000-0002-1825-0097__https://github.com/example-imaging-lab/cell-counter",
    "@type": "pulse:Contribution",
    "schema:author": {"@id": "https://orcid.org/0000-0002-1825-0097"},
    "pulse:contributionTo": {"@id": "https://github.com/example-imaging-lab/cell-counter"},
    "pulse:contributionCount": 212
  },
  {
    "@id": "https://github.com/sam-rivera-demo__https://github.com/example-imaging-lab/cell-counter",
    "@type": "pulse:Contribution",
    "schema:author": {"@id": "https://github.com/sam-rivera-demo"},
    "pulse:contributionTo": {"@id": "https://github.com/example-imaging-lab/cell-counter"},
    "pulse:contributionCount": 37
  },
  {
    "@id": "https://doi.org/10.5555/cell-counter.2024",
    "@type": "schema:ScholarlyArticle",
    "schema:name": "Counting cells in crowded microscope images",
    "pulse:doi": ["10.5555/cell-counter.2024"],
    "schema:author": [
      {"@id": "https://orcid.org/0000-0002-1825-0097"},
      {"@id": "https://github.com/sam-rivera-demo"}
    ],
    "schema:sourceOrganization": [{"@id": "https://ror.org/02s376052"}],
    "pulse:hasDeposit": [
      {"@id": "urn:pulse:deposit:infoscience:00000000-0000-4000-8000-000000000001"}
    ]
  },
  {
    "@id": "urn:pulse:profile:github:jcarberry-demo",
    "@type": "pulse:PlatformProfile",
    "pulse:platform": "pulse:GitHub",
    "pulse:platformUsername": ["jcarberry-demo"],
    "pulse:profileOf": {"@id": "https://orcid.org/0000-0002-1825-0097"},
    "schema:url": [{"@id": "https://github.com/jcarberry-demo"}]
  },
  {
    "@id": "urn:pulse:profile:github:sam-rivera-demo",
    "@type": "pulse:PlatformProfile",
    "pulse:platform": "pulse:GitHub",
    "pulse:platformUsername": ["sam-rivera-demo"],
    "pulse:profileOf": {"@id": "https://github.com/sam-rivera-demo"}
  },
  {
    "@id": "urn:pulse:org-profile:github:example-imaging-lab",
    "@type": "pulse:OrganizationProfile",
    "pulse:platform": "pulse:GitHub",
    "pulse:organizationHandle": "example-imaging-lab",
    "pulse:organizationProfileOf": {"@id": "https://github.com/example-imaging-lab"}
  },
  {
    "@id": "urn:pulse:deposit:infoscience:00000000-0000-4000-8000-000000000001",
    "@type": "pulse:Deposit",
    "pulse:platform": "pulse:Infoscience",
    "pulse:platformInternalId": "00000000-0000-4000-8000-000000000001",
    "schema:datePublished": "2024-05-17",
    "pulse:depositOf": {"@id": "https://doi.org/10.5555/cell-counter.2024"}
  }
  ]
}
```

Beside `output`, the response also carries `warnings` (anything GME could not
find or check), `stats` (counts and timings) and `extraction_run` (a
description of the run itself, [explained below](#how-gme-describes-its-own-run)).
The [API reference](v2-api-reference.md#response) lists every response field.

## Every field, in plain words

The ontology defines twelve kinds of things and 85 fields. The tables below
list all of them. The **Status** column says what to expect:

- **Required**: the ontology insists on it. If GME cannot find a required value,
  it still returns everything else and adds a warning.
- **Optional**: filled whenever a source provides it.
- ***Not filled yet***: the ontology defines the field, but GME does not
  fill it in this version.

A field shown with `[ ]` in the example can hold several values.

### Software repository (`schema:SoftwareSourceCode`)

A place where the code of a piece of software lives, such as a GitHub
repository.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `schema:name` | The repository's name | `cell-counter` | Required |
| `pulse:repositoryHandle` | Its short address on the platform, `owner/name` | `example-imaging-lab/cell-counter` | Required |
| `pulse:platform` | The website that hosts the code ([values](#platforms)) | `pulse:GitHub` | Required |
| `schema:author` | The people credited as its authors | Josiah and Sam | Required |
| `pulse:ownedBy` | The account the repository belongs to, a person or an organization | the lab | Optional |
| `schema:license` | The license that says how others may reuse the code, as a link to the [SPDX license list](https://spdx.org/licenses/) | BSD 3-Clause | Optional |
| `schema:programmingLanguage` | The programming languages the code is written in | Python, Jupyter Notebook | Optional |
| `schema:dateCreated` | When the repository was created | 14 March 2023 | Optional |
| `schema:citation` | Publications linked to the software: the ones its authors ask you to cite, and articles GME found about it | the paper | Optional |
| `pulse:describedBy` | The paper that describes the software itself, which its authors ask you to cite, read from `CITATION.cff`, `CITATION.bib` or a "How to cite" section of the README. Related work the README mentions is never one | the paper | Optional |
| `pulse:repositoryStars` | How many people starred (bookmarked) it on GitHub, at the time of the extraction | 42 | Optional |
| `pulse:repositoryForks` | How many copies (forks) other people made of it | 7 | Optional |
| `pulse:repositoryType` | What the repository mainly holds: software, data, documentation… ([values](#repository-types)) | `pulse:Software` | Optional |
| `pulse:discipline` | The research fields it belongs to, as Wikidata subjects ([values](#disciplines)). Left empty when GME finds no clear sign | Cell biology, Computer vision | Optional |
| `pulse:isForkOf` | If this repository is a copy of another one, which one | not a fork | Optional |
| `pulse:platformInternalId` | The platform's own number for the repository | | *Not filled yet* |
| `pulse:platformNodeId` | The platform's own global reference code for it | | *Not filled yet* |

GME takes the license from GitHub when GitHub recognises the license file.
When it cannot (often because the file adds extra text or bundles several
licenses), GME uses the license the authors declare in `CITATION.cff`, and
otherwise the closest standard license to the file's text. That last match can
miss a detail such as "version 2.1 *or any later version*". A repository whose
license matches no standard one gets no license, which is not the same as
having none.

### Person (`schema:Person`)

Someone who wrote, owns or contributed to the software, or wrote one of its
papers.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `schema:name` | The person's name | Josiah Carberry | Required |
| `pulse:orcidIdentifier` | Their [ORCID iD](https://orcid.org/), the lifelong number researchers use to sign their work | `0000-0002-1825-0097` | Optional |
| `pulse:hasProfile` | Their accounts on websites such as GitHub ([see profiles](#account-on-a-website-pulseplatformprofile)) | `jcarberry-demo` on GitHub | Optional |
| `org:hasMembership` | Their positions in organizations ([see memberships](#membership-orgmembership)) | postdoc at EPFL | Optional |
| `pulse:hasContribution` | Their work on repositories ([see contributions](#contribution-pulsecontribution)) | 212 commits to cell-counter | Optional |
| `pulse:hasAuthoredArticle` | Papers they wrote | the paper | Optional |
| `pulse:owns` | Repositories that belong to their personal account | none here | Optional |

A person needs at least an ORCID iD or one account, so that GME knows who they
are. Sam has no ORCID iD, so Sam's `@id` is a GitHub page.

### Account on a website (`pulse:PlatformProfile`)

One account of one person on one website. Keeping accounts separate from the
person lets GME link someone's GitHub and Infoscience identities without
pretending they are the same record.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `pulse:platform` | The website ([values](#platforms)) | `pulse:GitHub` | Required |
| `pulse:platformUsername` | The username on that website | `jcarberry-demo` | Optional, always filled by GME |
| `pulse:profileOf` | The person the account belongs to | Josiah | Optional, always filled by GME |
| `schema:url` | The person's web address, when it is on that same website | `https://github.com/jcarberry-demo` | Optional |
| `pulse:platformInstance` | For a website an institution runs on its own servers, such as a university's GitLab: that copy's address. Absent for the public site | | *Not filled yet* |
| `schema:name` | The name shown on that website | | *Not filled yet* |
| `schema:email` | The email address shown on that website | | *Not filled yet* |
| `pulse:platformInternalId` | The website's own number for the account | | *Not filled yet* |
| `pulse:platformNodeId` | The website's own global reference code for the account | | *Not filled yet* |

The ontology requires an account to carry at least a username, an email
address or a web address.

### Organization (`org:Organization`)

A university, an institute, a lab, a company, or a GitHub organization.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `schema:name` | The organization's name | École Polytechnique Fédérale de Lausanne | Required |
| `pulse:ror` | Its [ROR](https://ror.org/) identifier, the worldwide registry of research organizations | `https://ror.org/02s376052` | Optional |
| `pulse:hasOrganizationProfile` | Its accounts on websites such as GitHub | `example-imaging-lab` on GitHub | Optional |
| `pulse:organizationType` | What kind of organization it is ([values](#organization-types)) | `pulse:University` | Optional |
| `org:unitOf` | The larger organization it is part of | the lab is a unit of EPFL | Optional |
| `org:hasUnit` | The smaller units it contains | EPFL has the lab | Optional |
| `pulse:owns` | Repositories that belong to it | the lab owns cell-counter | Optional |

An organization needs at least a ROR identifier or one account. That is why
EPFL appears with its ROR page as `@id`, and the lab with its GitHub page.
The kind of organization comes from its ROR record, which says whether it is
a university, a company, a research facility and so on. An organization with
no ROR record, such as the lab, has no kind: GME does not guess.

### Organization account (`pulse:OrganizationProfile`)

One account of one organization on one website.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `pulse:platform` | The website ([values](#platforms)) | `pulse:GitHub` | Required |
| `pulse:organizationHandle` | The organization's name on that website | `example-imaging-lab` | Required |
| `pulse:organizationProfileOf` | The organization the account belongs to | the lab | Optional, always filled by GME |
| `pulse:platformInstance` | For a self-hosted website: that copy's address | | *Not filled yet* |
| `schema:name` | The name shown on that website | | *Not filled yet* |
| `schema:url` | The account's web address | | *Not filled yet* |
| `pulse:platformInternalId` | The website's own number for the account | | *Not filled yet* |

### Membership (`org:Membership`)

A person's position in an organization: who, where, as what, and when.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `org:organization` | The organization | EPFL | Required |
| `org:role` | The position held | Postdoctoral researcher | Optional |
| `time:hasBeginning` | When it started | 1 September 2021 | Optional |
| `time:hasEnd` | When it ended. Absent when it is still going on, or when no source says | 31 August 2024 (Sam) | Optional |

The person is the one whose `org:hasMembership` points at the membership. GME
reads positions from ORCID records (employment and education) and from what
people write on their GitHub accounts, such as their company.

### Contribution (`pulse:Contribution`)

How much one person worked on one repository.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `schema:author` | The person | Josiah | Required |
| `pulse:contributionTo` | The repository | cell-counter | Required |
| `pulse:contributionCount` | The number of commits (saved changes) GitHub counts for that person | 212 | Required |
| `pulse:firstContributionDate` | Date of their first commit | | Optional |
| `pulse:lastContributionDate` | Date of their latest commit | | Optional |
| `pulse:gitAuthorName` | The name written in the person's latest commit, which can differ from their GitHub profile name | | Optional |
| `pulse:gitAuthorEmail` | The email address written in the commits themselves | | *Not filled: GME does not collect it* |

The count is GitHub's running total at the time of the extraction, so asking
again a week later can give a higher number. For the dates, GME asks GitHub
for each person's first and latest commit in the repository, and the commit
author name comes from the latest of those commits. It does so for the
first 50 contributors GitHub lists; people beyond them get a count but no
dates or commit name, and so does everyone when GitHub cannot answer for a
very large repository. The email address in commits is personal contact
information, so GME leaves it out even though the ontology has a place for it.

### Scholarly article (`schema:ScholarlyArticle`)

A paper, thesis or other publication connected to the software or its people.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `schema:name` | The title | Counting cells in crowded microscope images | Required |
| `pulse:doi` | Its [DOI](https://www.doi.org/), the permanent identifier of a publication | `10.5555/cell-counter.2024` | Required |
| `schema:author` | The people who wrote it | Josiah and Sam | Required |
| `pulse:hasDeposit` | The places where it was published or archived ([see deposits](#deposit-pulsedeposit)) | the Infoscience record | Required |
| `schema:sourceOrganization` | The organization it comes from | EPFL | Optional |
| `pulse:hasCitationCount` | How many works cite it, and on what day OpenAlex reported that ([see citation counts](#citation-count-pulsecitationcount)) | | Optional, see below |

The citation count is filled for the papers a repository asks to be cited for
(its `pulse:describedBy`), when GME runs with
`V2_DESCRIBED_BY_ARTICLES_ENABLED`. It is off in the example. A count is true
on its date, like a repository's stars: GME reuses an OpenAlex record for up to
90 days, and the date stays the day it was read.

### Deposit (`pulse:Deposit`)

One copy of an article on one publication platform. The publication date
lives here, because the same paper can appear on several platforms on
different dates.

| Field | What it means | In the example | Status |
|---|---|---|---|
| `pulse:platform` | The platform ([values](#platforms)) | `pulse:Infoscience` | Required |
| `schema:datePublished` | When it was published on that platform | 17 May 2024 | Required |
| `pulse:platformInternalId` | The platform's own identifier for the record | an Infoscience record number | Optional, always filled by GME |
| `pulse:depositOf` | The article this is a copy of | the paper | Optional, always filled by GME |
| `pulse:accessRight` | Whether anyone can read it ([values](#access-rights)) | | *Not filled yet* |
| `pulse:publicationType` | What kind of publication it is ([values](#publication-types)) | | *Not filled yet* |
| `schema:publisher` | The publisher's name | | Optional, filled for OpenAlex records |

GME builds deposits from Infoscience records, and from OpenAlex records for the
papers a repository declares. An article found only through its DOI has no
deposit, and its missing `pulse:hasDeposit` is reported as a warning.

### Project (`schema:Project`)

A funded or organized project that produced software or papers. The ontology
defines it, but **GME does not produce projects yet**. Its nine fields are
listed for completeness:

| Field | What it means |
|---|---|
| `schema:name` | The project's name (required) |
| `schema:description` | A short description |
| `schema:url` | Its web page |
| `schema:funder` | The organizations that fund it |
| `schema:member` | The people taking part |
| `schema:sourceOrganization` | The organizations that host or run it |
| `pulse:projectOutput` | The repositories and papers it produced |
| `time:hasBeginning` | When it started |
| `time:hasEnd` | When it ended |

### Citation count (`pulse:CitationCount`)

How many works cite an article, as OpenAlex reported it on one day. An article
has at most one, and a count never comes without its date, nor a date without
its count. Not in the example, for the reason given
[above](#scholarly-article-schemascholarlyarticle).

| Field | What it means |
|---|---|
| `pulse:citationCount` | How many works cite the article (required) |
| `pulse:citationCountDate` | The day OpenAlex reported that count (required) |
| `pulse:hasYearlyCitationCount` | The count for each year of the citing works ([see below](#yearly-citation-count-pulseyearlycitationcount)) |

### Yearly citation count (`pulse:YearlyCitationCount`)

The part of a citation count made up of the works published in one year, read
on the same day. OpenAlex gives the last ten years.

| Field | What it means |
|---|---|
| `pulse:citationYear` | The publication year of the citing works (required) |
| `pulse:citationCount` | How many of them cite the article (required) |

## What the codes mean

Some fields only accept values from a fixed list, so that every answer uses
the same words. The values start with `pulse:` or `wd:`.

### Platforms

`pulse:platform` names the website an account, repository or record lives on:
`pulse:GitHub`, `pulse:GitLab`, `pulse:Bitbucket`, `pulse:HuggingFace`,
`pulse:ORCID`, `pulse:ROR`, `pulse:Zenodo`, `pulse:Infoscience` (EPFL's
publication archive), `pulse:ETHZResearchCollection` (ETH Zurich's),
`pulse:OpenAlex`, `pulse:SNSF` (the Swiss National Science Foundation),
`pulse:RenkuLab`, `pulse:SWISSUbase` and `pulse:EPFLGraph`.

### Organization types

`pulse:University`, `pulse:ResearchInstitution`, `pulse:PrivateCompany`,
`pulse:NonProfitOrganization`, `pulse:GovernmentAgency`, `pulse:Publisher`,
`pulse:SoftwareProject`, `pulse:CommunitySpace` and
`pulse:OtherOrganizationType`.

### Repository types

`pulse:Software`, `pulse:Data`, `pulse:Model` (a trained machine-learning
model), `pulse:Space` (a hosted demo app), `pulse:Documentation`,
`pulse:EducationalResource` and `pulse:Other`.

### Publication types

`pulse:JournalArticle`, `pulse:ConferencePaper`, `pulse:Preprint`,
`pulse:BookChapter`, `pulse:Dissertation`, `pulse:Report`, `pulse:Poster`,
`pulse:Presentation`, `pulse:DatasetPublication`, `pulse:SoftwarePublication`,
`pulse:Workflow`, `pulse:Image`, `pulse:Video`, `pulse:PhysicalObject` and
`pulse:OtherPublicationType`.

### Access rights

`pulse:OpenAccess` (anyone can read it), `pulse:EmbargoedAccess` (open after
a waiting period), `pulse:RestrictedAccess` (some people can read it) and
`pulse:ClosedAccess` (not publicly readable).

### Disciplines

Research fields are [Wikidata](https://www.wikidata.org/) subjects, from a
list of 1,652. The example uses `wd:Q7141`
([Cell biology](https://www.wikidata.org/wiki/Q7141)) and `wd:Q844240`
([Computer vision](https://www.wikidata.org/wiki/Q844240)). Replace `wd:` with
`https://www.wikidata.org/wiki/` to open any of them. The
[interactive ontology](architecture/ontology/index.html) lists them all.

## How GME describes its own run

Every answer also says when it was made and by which version of GME, in the
`extraction_run` field. This is what makes an answer traceable: anyone can see
how old it is and what produced it.

```json title="extraction_run"
{
  "@graph": [
    {
      "@id": "urn:pulse:run:6f0c1d2e-8a4b-4c3d-9e5f-0a1b2c3d4e5f",
      "@type": "pulse:ExtractionRun",
      "prov:startedAtTime": "2026-12-02T10:15:03Z",
      "prov:endedAtTime": "2026-12-02T10:15:41Z",
      "pulse:extractedBy": "urn:pulse:agent:git-metadata-extractor:4.4.0",
      "pulse:extractionSeed": ["https://github.com/example-imaging-lab/cell-counter"]
    },
    {
      "@id": "urn:pulse:agent:git-metadata-extractor:4.4.0",
      "@type": "prov:SoftwareAgent",
      "schema:name": "git-metadata-extractor",
      "schema:softwareVersion": "4.4.0"
    }
  ]
}
```

| Field | What it means |
|---|---|
| `prov:startedAtTime`, `prov:endedAtTime` | When the run started and finished |
| `pulse:extractedBy` | The program that did it, described in the second node: its `schema:name` and `schema:softwareVersion`. Each version has its own address, so runs made by different versions never share one |
| `pulse:extractionSeed` | The address GME was asked about |
| `prov:used` | Which version of each data source the run read, when it read the open-pulse-sources indexes. Each version is a `pulse:SourceSnapshot` node with its name, version, address and date |

## Even more detail: the raw layer

The answer above is the **canonical** layer: one cleaned-up description per
thing, the same shape whatever the source. Some details have no place there,
because they describe one website's view of something rather than the thing
itself. A follower count is a fact about a GitHub account, not about a person.

When the service runs with `V2_SUBSTRATE_ENABLED=true`, the response adds a
`substrate` field: the **raw** layer. It keeps what each source said
separately, one group per source and per run, and is never rewritten. It holds
the same things as the canonical answer, plus the fields below. "GME fills" marks what this
version reads from GitHub; the other fields are defined for other harvesters
of the same ontology.

**Repository.** GME fills: the description, the web address, whether it is
archived, its visibility (public, private or internal), the default branch,
the dates of the last change and the last push, the numbers of watchers,
open issues, releases and tags, whether the wiki, discussions and GitHub Pages
are switched on, its keywords, and links to its code of conduct, security
policy and public-code manifest (`publiccode.yml`). Defined for other sources:
download, like, file, branch, dependency and dependent counts, the packages it
depends on and that depend on it, its README, funding file and other external
links, related repositories, other identifiers, its spoken language, whether
it is a template, and Hugging Face details (task, pipeline tag, library,
framework, modality, dataset splits and configurations, app SDK, hardware,
running status, gated access, large-file counts).

**Account of a person.** GME fills: the biography, company, location, picture,
web address, follower and following counts, the number of public
repositories, the dates the account was created and last changed, and the
public email address with its personal part scrambled (replaced by a code
computed from it). Defined for other sources: the number of public gists and
links to other social networks.

**Account of an organization.** GME fills: the description, location, web
address, follower count and date of the last change.

**Person, organization, article, membership.** Defined for other sources: a
person's biography, country, keywords, grants and other identifiers; an
organization's members, collections and other identifiers; an article's
abstract, license, keywords, version, related repositories, references,
contributors, funders, communities and file count; a membership's department,
qualification and type (employment, education or society membership). GME
fills an article's creation date and keywords when its source gives them.

**Other kinds of things in the raw layer.** Grants (`pulse:Funding`),
communities and curated collections (`pulse:Community`, `pulse:Collection`)
and identifiers from other systems (`pulse:ExternalIdentifier`) are defined
for other sources. Every raw record also points with `pulse:partOfRun` to a
`pulse:ExtractionOutput`, which says which source and which run it came from,
and when the output was made (`prov:generatedAtTime`). That is the time of the
extraction, not necessarily when the source was read: GME may reuse an answer
it saved earlier, for up to 30 days by default.

## What GME cannot tell you

- **Numbers are snapshots.** Stars, forks and commit counts are what GitHub
  reported at the moment of the extraction.
- **Very large projects may be incomplete.** When GitHub refuses to list the
  full contributor history, GME looks at recent commits only, and says so in
  `warnings`.
- **It only says what a source says.** GME does not invent an ORCID iD, a DOI,
  an author or a date to fill a gap. A missing required value becomes a
  warning, not a guess. A discipline appears only when GME finds a clear sign
  of it.
- **Personal details stay out of the main answer.** Biographies, locations,
  pictures and follower counts are only in the raw layer, and email addresses
  are scrambled there.

## Try it on your own repository

With a running instance (see [Getting started](getting-started.md)):

```bash
curl -s -H "Authorization: Bearer $API_TOKEN" \
  "http://localhost:1234/v2/extract/github.com/OWNER/REPOSITORY"
```

To see an answer as an interactive page instead of JSON, the
`gme-explain-data` helper (`just explain-data <response.json>`) draws the
graph and lists every entity by type.
