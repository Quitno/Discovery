# PataMahali v2 — patch notes and deployment checklist

**Build ID:** `seo-analytics-v2-20261222`  
**Prepared:** 22 December 2026  
**Product:** PataMahali — Find a place. Make it yours.  
**Operator:** Toror Technology & Innovations Ltd  
**Public base URL:** `https://trorinovationstech.co.ke/`

This is an overlay update for the existing Flask/SQLite project. It is not a replacement database and it does not contain a new property inventory. Keep the existing repository, production database, uploaded photos, partner records and settings.

## What this patch changes

### 1. PataMahali-first presentation

- Makes the PataMahali finder and search links the primary homepage content.
- Keeps Toror Technology & Innovations Ltd clearly identified as the platform operator and retains the links to the wider Toror network after the PataMahali discovery section.
- Removes synthetic, illustrative `UNVERIFIED` property photo cards from public `/homes` search results. A category with no real public matches now displays a direct no-live-matches message instead of examples that could be mistaken for available properties.

### 2. Nine search-intent landing pages

Adds and wires these canonical pages:

- `/real-estate-kenya`
- `/rentals-kenya`
- `/airbnb-kenya`
- `/property-for-sale-kenya`
- `/land-for-sale-kenya`
- `/commercial-property-kenya`
- `/student-accommodation-kenya`
- `/hotels-guesthouses-kenya`
- `/warehouses-godowns-kenya`

Each page uses its own title, description, content, FAQs and canonical URL. Existing legacy category URLs are retained as redirects where applicable. The pages show current public listings where inventory exists; they do not manufacture listings.

### 3. Natural-language search

Adds `search_intent.py` with 64 deterministic acceptance examples spanning English, Swahili, Sheng, common property wording and common Airbnb spelling variants. The finder uses the interpreted category while preserving useful location terms such as Nairobi, Ruiru and other supported Kenyan areas.

The vocabulary covers residential rentals, short stays, hotels and guest houses, sales, land, commercial premises, industrial space, student accommodation and general property searches. This is a tested starter vocabulary, not a claim to understand every Kenyan language or every possible spelling.

### 4. Analytics quality and privacy

- Adds traffic classes for `human_candidate`, `known_crawler`, `ai_crawler`, `suspected_automation` and `legacy_unknown`.
- Leaves pre-existing historical sessions labelled `legacy_unknown`; old browser counts are not retrospectively represented as verified human traffic.
- Stores keyed network and user-agent fingerprints, not raw IP addresses.
- Records an engaged session only after at least 1.8 seconds and a browser interaction signal.
- Excludes known crawlers and non-engaged sessions from the primary engaged-browser, popular-page and search-demand figures.
- Flags high-volume, broad page sweeps as suspected automation; this is a heuristic, not proof that a visitor is a bot.
- Removes malformed `{search_term_string}` placeholders from search-demand reporting and orders latest search matches by newest event first.

An engaged browser is still not proof of a unique human identity. Automation can imitate interactions, and people sharing a network may affect heuristic classification.

### 5. Imported property inventory and verification

The administration page is available at `/manage-admin/imported-properties` (the existing source-listings route remains supported).

The importer accepts:

- CSV inventory batches of up to 250 rows (CSV file maximum 5 MB).
- An optional ZIP archive of property photos (archive maximum 100 MB; supported photos are processed into local WebP files).
- A maximum of 3,000 archive entries and a maximum expanded archive size of 100 MB.

Required CSV headers:

`title,category,property_type,price_amount,price_period,location_name,county,advertiser`

Optional CSV headers:

`description,bedrooms,bathrooms,floor_area,local_area,photos,source_name,source_url,source_reference,contact_phone,contact_email,permission_notes`

For `photos`, list exact filenames from the ZIP, separated by commas or semicolons. The filenames are matched by basename.

Accepted category values include `residential`, `short_stay`, `commercial`, `industrial`, `land_sale` and `property_sale`. Common aliases such as `rentals`, `bnb`, `airbnb`, `plots`, `sale`, `warehouse` and `student_accommodation` are normalised during import.

Accepted `price_period` values are `per month`, `per night`, `per day`, `per year`, `total price` and `per square foot`. The importer requires a positive actual price and a recognised county.

**Every imported row is private by default.** Importing a record or attaching a photograph does not grant republication rights. The administrator must separately confirm all four checks:

1. Permission to reuse the property advert and photographs.
2. Current availability.
3. The advertiser's authority to advertise the property.
4. Location accuracy.

The administrator must also record permission evidence, and the property must have a positive price, location, contact detail and locally stored photograph. Only then can it be published with the `PataMahali checked` label. The label describes the platform's stated listing checks; it does not prove legal ownership or replace title verification.

Publication starts a 14-day freshness period. When that period expires, the imported property stops appearing in public search and the sitemap until it is checked again. Existing third-party/source records are preserved in the database but the additive migration gives them no permission evidence by default, so they remain private until properly checked.

No property records were added or approved as part of preparing this patch because no authorised inventory or photo permissions were supplied.

### 6. Indexing and discovery

- Sets `/homes` to `noindex,follow` because it is a parameter-driven search tool.
- Adds the nine dedicated category pages to the sitemap.
- Includes public property-detail pages, their locally available property image references, and location/category routes backed by real inventory.
- Keeps pending imported listings and private previews out of the sitemap.
- Updates `robots.txt` and `/llms.txt` with PataMahali-first product identity, the operator, categories, search vocabulary and listing-check approach.
- Adds `X-PataMahali-Build: seo-analytics-v2-20261222` to application responses.

Sitemap submission, Google indexing and Bing indexing are not performed by this source-code patch. Search engines choose when and whether to crawl and index the pages.

### 7. Persistent storage declaration

`render.yaml` declares a 1 GB disk mounted at `/var/data` and sets `DATA_DIR=/var/data`. SQLite and uploaded property files use that directory. This configuration does not prove that the existing Render service is actually using the disk: verify the deployment and restart persistence after release.

## Files changed by the patch

- `app.py`
- `render.yaml`
- `search_intent.py` (new)
- `tests/test_search_intent.py` (new)
- `templates/admin_analytics.html`
- `templates/admin_source_listings.html`
- `templates/base.html`
- `templates/homes.html`
- `templates/index.html`
- `templates/property_search_page.html`
- `templates/source_listing_detail.html`
- `PATAMAHALI-V2-PATCH-NOTES-2026-12-22.md` (this document)

## Validation performed in the preparation workspace

- Python syntax compilation: passed for `app.py` and `search_intent.py`.
- Search intent tests: 4 tests passed, including all 64 acceptance examples.
- Jinja parsing: all 76 HTML templates parsed successfully.
- Static review of CSV insert SQL: 36 placeholders match 36 bound values.
- Live Render integration: not performed.
- Flask test-client integration: not performed because Flask/Werkzeug were not installed in the preparation workspace and package installation could not reach the package index. Do not interpret the static checks as a successful production test.

## Safe deployment sequence

1. **Back up production first.** From the current running administration panel, create and download a full application backup. Confirm it contains the SQLite database and uploaded files. Store an independent copy off Render. Do not overwrite the old backup.
2. **Confirm the target.** Check the GitHub repository, deployment branch and Render service name before editing. The source project is the supplied `Discovery-main` project.
3. **Overlay the patch at the repository root.** Preserve every existing project file. Do not upload the patch into a new nested folder, and do not delete or replace the production database or `DATA_DIR` uploads.
4. **Commit and deploy.** Let Render install the existing `requirements.txt` and deploy the intended branch. Check the build log for a successful startup and the health check.
5. **Verify the build header.** In PowerShell:

   ```powershell
   (Invoke-WebRequest -Uri "https://trorinovationstech.co.ke/" -Method Head).Headers["X-PataMahali-Build"]
   (Invoke-WebRequest -Uri "https://trorinovationstech.co.ke/homes" -Method Head).Headers["X-Robots-Tag"]
   ```

   Expected values are `seo-analytics-v2-20261222` and `noindex, follow` respectively. If the first header is absent or different, the requested build is not confirmed on that route.

6. **Check persistence.** In the admin dashboard, confirm the persistent-storage warning is gone. Create a harmless test setting or test record, restart the Render service, and confirm it remains. Confirm that existing property photos and files still open. Do not test by deleting real data.
7. **Check public pages.** Open the homepage, each of the nine landing pages, `/homes`, one current published property detail and the sitemap. Confirm that `/homes` no longer displays illustrative unverified property cards and that private source adverts cannot be opened publicly.
8. **Check admin import carefully.** Test with one authorised property record and one permitted photograph before attempting a large batch. Verify that the imported record stays private until all four checks and evidence are completed. Do not certify an advert or photo without permission.
9. **Submit the sitemap.** After the deployment is stable, submit `https://trorinovationstech.co.ke/sitemap.xml` through the owner's Google Search Console and Bing Webmaster Tools accounts. Inspect the homepage, nine category pages and genuine published listings. This patch does not perform private-account submissions.
10. **Monitor clean analytics.** Treat new engaged-browser figures as quality indicators, not identity verification. Historical records remain `legacy_unknown` and must not be added to new human-candidate totals.

## Important limits

- This patch does not deploy itself to GitHub or Render.
- It does not attach or prove the live Render disk is active.
- It does not verify domain ownership in Search Console or Bing Webmaster Tools, request indexing, or guarantee rankings.
- It does not provide a new property feed or add any third-party adverts. Obtain written permission and real current details before importing another party's advert or photographs.
- The application still requires production integration tests after deployment. Back up before migration and verify data persistence before relying on the new importer.
