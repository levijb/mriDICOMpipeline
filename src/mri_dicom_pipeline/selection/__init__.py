"""Scan selection: the select command and the rules behind it.

command.py   the select command: reads converted sessions, writes its reports and publishes
metadata.py  normalized header records and published-volume facts, cached per session
identity.py  what each volume is: roles, acquisitions, links and contrast phase
rules.py     profiles, gates, ranking and the fate of every volume
bids.py      the BIDS plan and dataset files for select --bids

Nothing is imported here, so importing one module does not load the others.
"""
