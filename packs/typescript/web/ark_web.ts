// ARK's checks for every page a web app's tests open (B5b). Written by ARK; do not edit.
//
// - `launch()` opens headless Chromium: ARK's own build in its sandbox
//   ($ARK_BROWSER), Playwright's otherwise (`npx playwright install chromium`).
// - `checkPage(page)` fails on a page without its security headers
//   (X-Content-Type-Options: nosniff, a Content-Security-Policy, B7), on serious or
//   critical accessibility problems (axe-core, when $ARK_AXE names it), and on a
//   page heavier than the budget.
// - B10a, a mobile app (an installable web app): `mobilePage(browser)` opens a page
//   on a phone (390x844, touch, a mobile browser, service workers on), and
//   `checkInstallable(page)` also fails on what stops it installing or fitting a
//   phone: no viewport meta, no valid manifest (name, start_url, standalone display,
//   icons), no active service worker, a page that scrolls sideways, or tap targets
//   under 24x24 px (WCAG 2.5.8).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { type Browser, chromium, type Page } from "playwright-core";

/** The budget for one page once it has loaded: bytes transferred and requests made. */
export const MAX_PAGE_BYTES = 500 * 1024;
export const MAX_REQUESTS = 30;

export async function launch(): Promise<Browser> {
  const executablePath = process.env.ARK_BROWSER;
  return executablePath ? chromium.launch({ executablePath }) : chromium.launch();
}

export async function checkPage(page: Page): Promise<void> {
  if (/^https?:\/\//.test(page.url())) {
    const headers = (await page.request.get(page.url())).headers();
    assert.equal(
      (headers["x-content-type-options"] ?? "").toLowerCase(),
      "nosniff",
      "the page must send X-Content-Type-Options: nosniff",
    );
    assert.ok(headers["content-security-policy"], "the page must send a Content-Security-Policy");
  }
  const axe = process.env.ARK_AXE;
  if (axe) {
    // Evaluated through the driver, so a strict Content-Security-Policy still allows it.
    await page.evaluate(readFileSync(axe, "utf8"));
    const problems = await page.evaluate(async () => {
      type Violation = { id: string; help: string; impact: string; nodes: unknown[] };
      type Axe = { run(d: Document, o: object): Promise<{ violations: Violation[] }> };
      const { axe } = globalThis as unknown as { axe: Axe };
      const result = await axe.run(document, { resultTypes: ["violations"] });
      return result.violations
        .filter((v) => v.impact === "serious" || v.impact === "critical")
        .map((v) => `${v.id}: ${v.help} (${v.nodes.length} element(s))`);
    });
    assert.deepEqual(problems, [], `accessibility: ${problems.join("; ")}`);
  }
  const [size, count] = await page.evaluate(() => {
    const entries = [
      ...performance.getEntriesByType("navigation"),
      ...performance.getEntriesByType("resource"),
    ] as PerformanceResourceTiming[];
    const bytes = entries.reduce((sum, e) => sum + (e.transferSize || e.encodedBodySize || 0), 0);
    return [bytes, entries.length] as const;
  });
  assert.ok(size <= MAX_PAGE_BYTES, `page weight ${size} bytes is over ${MAX_PAGE_BYTES}`);
  assert.ok(count <= MAX_REQUESTS, `${count} requests is over ${MAX_REQUESTS}`);
}

/** B10a: the phone a mobile app's tests use. */
export const PHONE_VIEWPORT = { width: 390, height: 844 };

/** A page on a phone: its screen, touch and mobile browser, with service workers on. */
export async function mobilePage(browser: Browser): Promise<Page> {
  const context = await browser.newContext({
    viewport: PHONE_VIEWPORT,
    deviceScaleFactor: 3,
    isMobile: true,
    hasTouch: true,
    serviceWorkers: "allow",
  });
  return context.newPage();
}

/** `checkPage`, and assert the app installs and fits a phone (B10a). */
export async function checkInstallable(page: Page): Promise<void> {
  await checkPage(page);
  const problems = await page.evaluate(async () => {
    const found: string[] = [];
    const viewport = document.querySelector('meta[name="viewport"]');
    if (!viewport || !/width=device-width/.test(viewport.getAttribute("content") ?? "")) {
      found.push('no <meta name="viewport" content="width=device-width, initial-scale=1">');
    }
    const link = document.querySelector<HTMLLinkElement>('link[rel="manifest"]');
    if (!link) {
      found.push('no <link rel="manifest">');
    } else {
      try {
        type Icon = { sizes?: string };
        type Manifest = {
          name?: string;
          short_name?: string;
          start_url?: string;
          display?: string;
          icons?: Icon[];
        };
        const m = (await (await fetch(link.href)).json()) as Manifest;
        if (!m.name && !m.short_name) found.push("the manifest has no name");
        if (!m.start_url) found.push("the manifest has no start_url");
        if (!["standalone", "fullscreen", "minimal-ui"].includes(m.display ?? "")) {
          found.push("the manifest's display is not standalone, fullscreen or minimal-ui");
        }
        const sizes = (m.icons ?? []).flatMap((i) => String(i.sizes ?? "").split(/\s+/));
        if (!sizes.includes("any") && !(sizes.includes("192x192") && sizes.includes("512x512"))) {
          found.push('the manifest needs 192x192 and 512x512 icons, or an SVG icon ("any")');
        }
      } catch (e) {
        found.push(`the manifest is not valid JSON: ${String(e)}`);
      }
    }
    if (!("serviceWorker" in navigator)) {
      found.push("this browser has no service workers");
    } else {
      const ready = await Promise.race([
        navigator.serviceWorker.ready.then(() => true),
        new Promise<boolean>((resolve) => setTimeout(() => resolve(false), 5000)),
      ]);
      if (!ready) found.push("no service worker was active within 5 s");
    }
    const wide = document.documentElement.scrollWidth;
    if (wide > window.innerWidth + 1) {
      found.push(`the page scrolls sideways (${wide}px wide on a ${window.innerWidth}px screen)`);
    }
    const targets = document.querySelectorAll<HTMLElement>(
      'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"]',
    );
    const small = [...targets]
      .filter((e) => {
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && (r.width < 24 || r.height < 24);
      })
      .map((e) => e.id || (e.textContent ?? "").trim().slice(0, 20) || e.tagName.toLowerCase());
    if (small.length) found.push(`tap targets under 24x24 px: ${small.slice(0, 5).join(", ")}`);
    return found;
  });
  assert.deepEqual(problems, [], `installable: ${problems.join("; ")}`);
}
