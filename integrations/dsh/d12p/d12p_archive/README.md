# Verified archive supplement

This optional adapter merges a pre-existing archive result with an authenticated full-date reader. It does not scan directories, create a server, start a model, or grant access to an archive. Installing the Python package alone enables no data source. The independent W11 manual backup utility does not assert live access.

## Host contract

Create a Caller inside the trusted desktop tool handler. Verify the active main conversation in the registered project, the agent and session object identities, live working directory, delegation depth, and permanent project binding before starting and immediately before returning. Set channel to dsh only for that handler. Bind the original workspace and its approved domain independently. Keep the session and time out of model-controlled tool arguments. Revalidate the current caller in active(session). Do not forward archive IDs, request bodies or raw text into debug or telemetry logs.

The only accepted user parameters are query, limit and min_score. Pass a backend with open(caller, request, augmented=bool). The returned one-use lease supplies the original baseline records, active(), valid(row), full_users() and render(rows). The host must retain its established ACL, registration, current-session exclusion, backup identity, author, visibility and revocation checks. valid must verify each exact source, version, role, original text and offsets. A trusted renderer must reconstruct citations from these records only.

A record contains source, session, id, positive integer version, role, time in Unix milliseconds, start and end as half-open character positions, and text. A supplied known_at must fall between the original time and the caller cutoff. Only a complete original user statement with complete=True and start=0 can enter the optional ranking packet. An old snippet is still valid as a historical citation. An assistant reply cannot become a user assertion. Live identity or version changes invalidate output.

## Two phases

Start the archive lookup while the original scoped search runs. At merge time give the private worker the original result over a local, non-logging channel. Keep the old result unchanged. Pass its verified cl100k_base tokenizer for count_tokens and the desktop package's enhance_packet as enhance. Use only a trusted local provider under the same active grant. Enhancement is off by default. An authorized host can continue to return its original citations with the switch off.

~~~python
from d12p_archive import begin

pending = begin(request=arguments, authority=caller, backend=archive, enabled=opt_in)
base = ordinary_scoped_search()
result = pending.finish(base, count_tokens=tokenizer, enhance=reader, provider=provider)
if still_authorized() and result["suffix"]:
    base = "\n\n".join(filter(None, (base, result["suffix"])))
~~~

Only the suffix and content-free status counts are returned. Exact duplicates in the original text are omitted. Eligible old excerpts have priority, at most three excerpts, two per source, up to 420 characters each. The supplement is limited to 8,192 UTF-16 units. Time and source headers count toward the combined 4,500-token budget. An over-limit original result remains the host's responsibility and receives no supplement. Extra related sources pass as a complete group or are omitted. Generated response prose is never published by this adapter. A rejected reader result leaves only the still-authorized original quotes.

## Offline test

Run the first command from the package root for verification or the second for the archive test alone. All records, identities and responses are fictional. The test meter is deterministic and does not load production data.

~~~text
python -I -S -B -X utf8 verify.py
python -B -S -X utf8 tests/test_route.py
~~~

License is Apache-2.0 under the repository's main license. Host mappings, user databases, credentials and production paths are excluded from this package.
