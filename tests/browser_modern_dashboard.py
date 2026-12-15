"""Browser interaction smoke test with synthetic data; never calls Kickbase."""
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
from test_modern_dashboard import fixture_html

def run():
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"dashboard.html"
        path.write_text(fixture_html(Path(d)),encoding="utf-8")
        with sync_playwright() as pw:
            browser=pw.chromium.launch()
            for width,height in [(1440,900),(390,844)]:
                page=browser.new_page(viewport={"width":width,"height":height})
                errors=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.goto(path.as_uri())
                page.locator("body.md-active").wait_for()
                assert page.locator("#overview").is_visible()
                assert not page.locator("#squad").is_visible()
                assert page.locator("#overview").get_by_text("11,84 Mio. €",exact=True).first.is_visible()
                page.locator('.md-nav [data-tab="opponents"]').click()
                assert page.locator("#opponents").is_visible()
                assert not page.locator("#overview").is_visible()
                assert page.locator("#opponents-table tbody tr:visible").count()==4
                page.locator('[data-preset="p2p"]').click()
                assert page.locator("#opponents-table tbody tr:visible").count()==2
                page.locator('#opponents [data-filter="q"]').fill("Moore")
                assert page.locator("#opponents-table tbody tr:visible").count()==1
                page.locator('#opponents [data-reset]').click()
                assert page.locator("#opponents-table tbody tr:visible").count()==4
                page.locator('#opponents [data-filter="price"]').fill("9")
                assert page.locator("#opponents-table tbody tr:visible").count()==1
                page.locator('#opponents [data-reset]').click()
                page.locator('#opponents-table th').filter(has_text="Prognose").first.locator("button").click()
                assert "Market Test" in page.locator("#opponents-table tbody tr").first.inner_text()
                page.locator('#opponents-table a[data-player="31"]').click()
                assert page.locator("#bid-panel").is_visible()
                assert page.locator('#bid-panel input[name="player"]').input_value()=="31"
                assert page.locator('#bid-panel input[name="amount"]').input_value()==""
                assert page.locator('#bid-panel input[name="csrf"]').input_value()=="TOKEN"
                assert page.locator('#bid-panel form').get_attribute("method")=="post"
                page.locator('.md-nav [data-tab="lineup"]').click()
                assert page.locator(".md-pitch-player:visible").count()==11
                page.locator('.md-nav [data-tab="history"]').click()
                assert page.locator("#history .loglink").get_attribute("href")=="/log?name=Run_000091.txt"
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2"),"Horizontal page overflow"
                assert not errors,errors
                print(f"Browser interaction checks passed at {width}x{height}")
                page.close()
            browser.close()

if __name__=="__main__":
    run()
