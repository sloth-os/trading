# Prior art: comparable products, projects and studies

Date of all look-ups: 2026-12-22. The question: what do comparable products do, where is this platform ahead, where behind, and what is
worth building next?

Marks: **[V]** read on the linked page, **[D]** known from a secondary source only, **[I]** a conclusion of this report. In a table a
link in the first column covers the whole row, unless a cell has its own. A few representatives were chosen for each group; this is
not a catalogue. Nothing was installed or tried out: the comparison rests on documentation, source files, release lists and papers.

## 1. Findings

1. **No product was found that combines the parts this platform combines** [I]: one server for a group, a simulated broker, a market that
   replays history without showing the future, strategies as rules instead of code, and language models under limits that the server enforces.
   Each part exists elsewhere, often in a better form.
2. **The nearest neighbour is QuantDinger**, an open-source, self-hosted, multi-user platform with AI research and backtests. It has
   more markets, more statistics and real brokers. It runs user-written Python and needs a database server, a message broker and
   two caches. This platform is smaller, safer to open to strangers, and better for learning (section 2).
3. **Behind the education simulators in classroom rules.** They limit the size of a position, forbid very cheap shares, demand a minimum of
   activity, compare the result with an index and give the teacher a view of the class. Here competitions exist, but not these rules (section 3).
4. **No study we read shows that a language model beats the market reliably.** The careful ones find that the advantage disappears with
   longer periods, more symbols, or dates after the model was trained. The public contests were too short and too small to
   prove anything, in either direction (section 4).
5. **One run of a model proves nothing.** The same model with the same prompt trades differently each time. This platform shows one run and one
   curve. Repeating a run and showing the spread is the most valuable thing to build next (section 7, rank 1).
6. **The way model keys are handled here is sound.** A widely used chat application had to publish a security notice in June 2026 because it let
   users enter internal network addresses as a model endpoint. This platform refused them from its first version (section 5).

