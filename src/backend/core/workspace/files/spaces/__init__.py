"""The directory trees an account can open; start at ``files``.

``access`` grants them, ``leases`` holds the account's lock around every change and grant read,
``files`` operates on them, ``folders`` keeps the folder rows of the personal space, ``text`` edits
online. ``tree`` and ``search`` walk directories, ``quota`` measures them, ``projects`` maps a project
to its folder, ``thumbnails`` caches previews. Mounting them in a sandbox is
``core.workspace.sandbox.spaces``.
"""
