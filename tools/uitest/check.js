// Read-only checks of the console and the experiments page in the installed Chrome. Never clicks a control.
//   cd <folder with puppeteer-core installed> && OUT=<dir> node ~/nightshift/tools/uitest/check.js [run id]
// Reports page errors, text cut off with "…", sideways overflow at phone width, and saves screenshots.
const puppeteer = require("puppeteer-core");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const OUT = process.env.OUT || ".";
const RUN = process.argv[2] || "";
(async () => {
  const browser = await puppeteer.launch({ executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless: true });
  const report = {};
  for (const [name, url] of [["console", `http://127.0.0.1:8788/${RUN ? "?run=" + RUN : ""}`], ["experiments", "http://127.0.0.1:8787/experiments"]]) {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    await page.setViewport({ width: 1440, height: 900 });
    await page.goto(url, { waitUntil: "domcontentloaded" });
    await sleep(8000);
    const r = { errors };
    r.ellipsis = await page.evaluate(() => [...document.querySelectorAll("body *")].filter((e) => e.children.length === 0 && /…|\.\.\.$/.test(e.textContent || "")).map((e) => e.textContent.slice(0, 60)).slice(0, 5));
    if (name === "console") {
      r.runs = await page.$$eval("#runSeg .seg-b", (bs) => bs.map((b) => b.innerText.replace(/\s+/g, " ")));
      r.limits = await page.evaluate(() => document.getElementById("risk")?.innerText.replace(/\s+/g, " ").slice(0, 400));
    } else {
      r.cards = await page.$$eval(".run", (rs) => rs.map((x) => x.innerText.replace(/\s+/g, " ").slice(0, 200)));
    }
    r.page_height = await page.evaluate(() => document.documentElement.scrollHeight);
    await page.screenshot({ path: `${OUT}/${name}-desktop.png` });
    await page.setViewport({ width: 390, height: 844, isMobile: true });
    await sleep(1500);
    r.phone_overflow_px = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    await page.screenshot({ path: `${OUT}/${name}-phone.png` });
    report[name] = r;
    await page.close();
  }
  console.log(JSON.stringify(report, null, 1));
  await browser.close();
})();
