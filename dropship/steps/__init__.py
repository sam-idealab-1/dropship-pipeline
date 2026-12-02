"""Pipeline steps, in the order they can run. Add new steps here.

A step is a function `run(ctx) -> dict`; see dropship/pipeline.py.
"""
from . import scrape_alibaba, select_products

STEPS = {
    scrape_alibaba.NAME: scrape_alibaba.run,
    select_products.NAME: select_products.run,
}
