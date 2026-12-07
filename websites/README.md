# Write for Oar and RamWeave

This directory contains the editable pages for the Oar project journal and the RamWeave website. A good field note describes a question, a test, what happened and what remains open. A small correction to an existing sentence is just as welcome. [Read the journal](https://oar.fish/story) · [Visit RamWeave](https://ramweave.com/)

## Submit a correction or a field note

1. To suggest wording without editing code, open the journal issue form. Give the public page or section, the text you propose and a source or reproducible observation for any factual claim. If you want a byline, say how to credit you. [Journal entry or correction](https://github.com/finn-ship-it/ramweave/issues/new?template=journal-or-correction.yml)
2. To edit a page directly, change its HTML and open a pull request. For a new journal entry, copy an existing `<article class="entry">` within `field-notes`, add the new entry in date order and give it a unique linkable `id`. Use an ISO date for the `datetime` attribute, a readable date for the reader and a short, specific headline. [Journal source](journal/index.html) · [RamWeave page source](network-web/index.html)
3. Link to public evidence for figures. Say how many physical devices a test used, whether a figure was measured or modelled, and what a participant could actually do. A useful failure makes a good entry. Keep participants’ identities, private tickets and account details out of submissions.
4. Preview the edited page, follow its links, then describe the change in the pull request. A maintainer reviews the submission. Publishing a reviewed edit to the live site is a separate step.

## Preview both pages

From the repository root, run the following command with Python 3.9 or later.

```sh
python3 -B websites/preview.py
```

Open `http://127.0.0.1:8000/` for RamWeave or `http://127.0.0.1:8000/story/` for the journal. Save an HTML, CSS or browser-script edit and refresh the page. Add `--port 0` to choose a free port automatically. Press Ctrl+C to stop.

The preview runs offline and serves a Mac ZIP built from your checkout. It uses labelled placeholders for the artwork and wordmarks. Community counts show the last verified readings shipped with the source and their dates. Report enrolment, scheduling and receipt lookups use a coordinator on the live site. Links to the prompt pilot, GitHub and source organisations open their public websites.

The RamWeave handoff example loads a 12,288-byte SQLite file with two drawing revisions. Once it loads, you can switch the browser offline, run the handoff, release holder A and save the database recovered from holder B. In the preview, `/downloads/studio.sqlite` serves the original example and `/downloads/mac-handoff.json` serves the receipt from the native tour on one physical Mac. The receipt includes the SHA-256 digest and both recovered rows. [Example database](network-web/example/studio.sqlite) · [Mac handoff receipt](network-web/example/mac-handoff.json)

| Source | Role |
| --- | --- |
| [journal/index.html](journal/index.html) and [journal/journal.css](journal/journal.css) | Field notes, measured results, capacity scenarios and journal layout. |
| [network-web/index.html](network-web/index.html) and [network-web/site.css](network-web/site.css) | Joining instructions, download links and RamWeave page layout. |
| [network-web/handoff-demo.js](network-web/handoff-demo.js) | Runs the browser handoff on the preview origin. |
| [network-web/network.js](network-web/network.js) and [network/ramweave-worker.py](network/ramweave-worker.py) | Browser form controls and the public report worker offered for download. |
| [network-web/community-count.js](network-web/community-count.js) and [community.mjs](community.mjs) | Shared display and read-only GitHub counts for both sites. Public pledges count thumbs-up reactions on the volunteer issue. |
| [community-readings.mjs](community-readings.mjs) and [refresh-community.mjs](refresh-community.mjs) | Dated fallback readings and the optional maintainer command that checks GitHub and updates them. |

The counter tests use local fixtures. With Node.js 22 or later, run `node --test websites/tests/*.test.mjs` from the repository root. The live prompt app, model, back-end coordinator and production artwork are served separately. The report pages credit NHS England for their figures. [Attribution and runtime notices](../THIRD-PARTY-NOTICES.md)

## Public community readings

The community activity workflow reads GitHub’s contributor count and the thumbs-up count on volunteer issue #1 using the repository’s automatic token. It publishes only a count and UTC measurement time for each metric in `snapshot.json` on the `community-activity` branch. Both reads must succeed before it updates the branch. Runs are scheduled for 00:17, 06:17, 12:17 and 18:17 UTC. GitHub may delay a scheduled run. Maintainers can also run it manually. [Public readings](https://raw.githubusercontent.com/finn-ship-it/ramweave/community-activity/snapshot.json) · [Workflow and run history](https://github.com/finn-ship-it/ramweave/actions/workflows/community-activity.yml)

When a live GitHub check fails, the website can use a newer reading for that metric from the public snapshot. It shows the source and original measurement time. A failed refresh preserves the most recent verified value, including a verified count of zero.

This assumes the repository remains public and uses GitHub’s standard `ubuntu-latest` runner, which GitHub provides free for public repositories. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
