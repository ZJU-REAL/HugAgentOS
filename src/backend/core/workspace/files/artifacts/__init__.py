"""Files with an id. ``lookup`` answers what an id opens: its database row first, then the registry.

- the row: ``service`` writes it for uploads and finished answers, ``space_rows`` keeps the rows of
  space files in step with the files, ``backfill`` creates rows only old messages know of
- the registry: ``store`` keeps one JSON record per generated file, on disk and in remote storage
- delivering: ``generated`` stores what a tool made, ``space_files`` moves it into the user's space
- reading: ``reader`` (parsed text and facts), ``text`` (online editing), ``summary``
- ``local_reference`` — files that stay on the user's own machine
- ``names`` finds a free name, ``refs`` reads file references out of tool results, ``location`` says
  where a file is shown, ``key_repair`` mends one historical kind of storage key
"""
