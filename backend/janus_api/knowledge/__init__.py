"""Knowledge: the company's own facts that ground every AI answer.

Sources (a file, a web page, pasted text, a one-line fact) are cut into passages and searched
with Postgres full-text search plus trigram similarity, so search needs no model and costs
nothing. `retrieve.search` is the one search every AI feature uses.
"""
