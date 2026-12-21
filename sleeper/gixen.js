// Executed by Playwright CLI in an ephemeral session with page scripts disabled.
async (page) => {
  const started = Date.now();
  const input = /* input */ null;
  if (!["inspect", "verify", "poll", "add"].includes(input.step))
    return "unknown";
  const origin = "https://www.gixen.com";
  const login = origin + "/main/home_1.php";
  const snipes = origin + "/main/home_2.php";
  const add = origin + "/autosnipe.php";
  page.setDefaultTimeout(8000);
  await page.unrouteAll();
  let posted = false;
  let sessionAdd = false;
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const destination = input.step === "add" ? add : login;
    if (
      request.resourceType() !== "document" ||
      url.origin !== origin ||
      (request.method() !== "GET" &&
        (request.method() !== "POST" || request.url() !== destination))
    ) {
      await route.abort();
      return;
    }
    if (request.method() === "POST") {
      const fields = new URL(origin + "/?" + request.postData()).searchParams;
      const matches = (name, expected) =>
        fields.getAll(name).length === 1 && fields.get(name) === expected;
      const accountOK = sessionAdd
        ? !fields.has("username") &&
          !fields.has("password") &&
          matches("submitted", "1") &&
          matches("snipegroup", "0")
        : matches("username", input.username) &&
          matches("password", input.password);
      if (
        posted ||
        !accountOK ||
        (destination === add &&
          (!matches("itemid", input.item) || !matches("maxbid", input.bid)))
      ) {
        await route.abort();
        return;
      }
      posted = true;
    }
    await route.continue();
  });

  let clickStarted = false;
  const submit = async (target, button) => {
    const user = page.locator('input[name="username"]').first();
    const password = page.locator('input[name="password"]').first();
    // Gixen places some controls in adjacent table rows outside the form element.
    const controls = [button];
    if (target === add) {
      // Inspect signs in first. Only accept the passwordless Add form in
      // that session, with Gixen's logout control and the default group.
      if (
        !(await page.locator('[name="username"], [name="password"]').count())
      ) {
        sessionAdd = await button.evaluate((el) => {
          const form = el.form;
          return (
            form?.id === "addsnipe" &&
            form.elements.namedItem("submitted")?.value === "1" &&
            form.elements.namedItem("snipegroup")?.value === "0" &&
            Array.from(document.querySelectorAll('input[type="submit"]')).some(
              (control) => /^log\s*out$/i.test(control.value.trim()),
            )
          );
        });
        if (!sessionAdd) throw new Error("Unrecognized session form");
      } else if (!(await user.count()) || !(await password.count())) {
        throw new Error("Incomplete credentials");
      }
      controls.push(
        page.locator('[name="itemid"]'),
        page.locator('[name="maxbid"]'),
      );
    }
    if (!sessionAdd) controls.push(user, password);
    for (const field of controls) {
      const safe = await field.evaluate(
        (el, url) =>
          el.form?.action === url &&
          el.form.method === "post" &&
          !el.hasAttribute("formaction") &&
          !el.hasAttribute("formmethod"),
        target,
      );
      if (!safe) throw new Error("Form changed");
    }
    if (!sessionAdd) {
      await user.fill(input.username);
      await password.fill(input.password);
    }
    clickStarted = true;
    await button.click();
    await page.waitForLoadState("domcontentloaded");
    return posted && new URL(page.url()).origin === origin;
  };

  if (input.step === "add") {
    try {
      await page.goto(add, { waitUntil: "domcontentloaded" });
      if (page.url() !== add) throw new Error("Unexpected form location");
      const item = page.locator('input[name="itemid"]');
      const bid = page.locator('input[name="maxbid"]');
      await item.fill(input.item);
      await bid.fill(input.bid);
      if (
        (await item.inputValue()) !== input.item ||
        (await bid.inputValue()) !== input.bid
      )
        throw new Error("Bid fields changed");
      const button = page.getByRole("button", { name: "Add", exact: true });
      return (await submit(add, button)) ? "submitted" : "unknown";
    } catch {
      // Once the click starts, a timeout can race the POST. Never infer it failed.
      return clickStarted || posted ? "unknown" : "unsent";
    }
  }

  await page.goto(origin + "/main/index.php", {
    waitUntil: "domcontentloaded",
  });
  if (new URL(page.url()).origin !== origin) return "unknown";
  const buttons = page.locator('input[type="submit"]');
  const loginIndex = await buttons.evaluateAll(
    (els, url) => els.findIndex((el) => el.form?.action === url),
    login,
  );
  if (loginIndex >= 0) {
    if (!(await submit(login, buttons.nth(loginIndex)))) return "unknown";
  } else if (input.step !== "verify") {
    // Only the read-back in this same session may already be signed in.
    return "unknown";
  } else if (
    await page
      .locator("a[href]")
      .evaluateAll(
        (links, url) =>
          links.some(
            (link) =>
              link.href === url && /^my snipes$/i.test(link.innerText.trim()),
          ),
        snipes,
      )
  ) {
    // The signed-in landing page can link to the table instead of showing it.
    await page.goto(snipes, { waitUntil: "domcontentloaded" });
    if (page.url() !== snipes) return "unknown";
  }
  // Wait for Gixen’s timed redirect. Never follow arbitrary account links.
  if (
    page.url().split("?")[0] === login &&
    (await page.locator('meta[http-equiv="refresh" i]').count())
  ) {
    await page.waitForURL(
      (url) => url.origin === origin && url.pathname === "/main/home_2.php",
      { waitUntil: "domcontentloaded" },
    );
  }
  if (new URL(page.url()).origin !== origin) return "unknown";
  const read = () =>
    page.evaluate(
      ({ item, bid, step }) => {
        // Read the Bid column, never Current bid, a title or a confirmation banner.
        const clean = (cell) =>
          cell?.innerText.trim().replace(/\s+/g, " ") || "";
        const polling = step === "poll";
        const entries = {};
        const record = (id, status) => {
          entries[id] =
            entries[id] && entries[id] !== status ? "check" : status;
        };
        const statusOf = (value, remaining) => {
          const status = value?.toLowerCase();
          if (status === "scheduled") return status;
          // OUTBID can appear while there is still time left. Only a final
          // Status cell can settle the auction, never a price or a missing row.
          const ended = remaining?.toLowerCase() === "ended";
          if (
            ended &&
            /^(?:bid under asking price|outbid|outsniped|lost)(?: why did i lose this auction\?)?$/.test(
              status,
            )
          )
            return "lost";
          if (
            (remaining === undefined || ended) &&
            (status === "won" || status === "lost")
          )
            return status;
          return status === "outbid" ? status : "check";
        };
        const edits = document.querySelectorAll('input[name^="editmaxbid_"]');
        if (step === "inspect") {
          for (const field of edits) {
            if (field.name === "editmaxbid_" + item) return "exists";
          }
        }
        const labelled = new Set();
        let recognized = false;
        for (const table of document.querySelectorAll("table")) {
          let columns;
          let continuation;
          for (const row of table.rows) {
            if (row === continuation) continue;
            const cells = Array.from(row.cells, clean);
            const index = (pattern) => cells.findIndex((v) => pattern.test(v));
            const id = index(/^(ebay )?item (number|#)$/i);
            const amount = index(/^(your |max )?bid$/i);
            const state = index(/^status$/i);
            if (id >= 0 && amount >= 0 && state >= 0) {
              labelled.add(table);
              columns = { id, amount, state, time: index(/^time to end$/i) };
              recognized = true;
              continue;
            }
            // In the two-row layout the first row has the number and edit controls.
            // A spanning thumbnail shifts Bid and Status left one cell on the next row.
            if (columns && row.cells[0]?.rowSpan === 2) {
              const number = cells[columns.id];
              const next = row.nextElementSibling;
              if (
                !/^\d{9,15}$/.test(number) ||
                next?.tagName !== "TR" ||
                columns.id !== 1 ||
                columns.amount !== 3 ||
                columns.state !== 5 ||
                row.querySelector('input[name="edititemid_' + number + '"]')
                  ?.value !== number
              )
                return "unknown";
              continuation = next;
              const status = statusOf(
                clean(next.cells[4]),
                clean(next.cells[1]),
              );
              if (polling) record(number, status);
              else if (number === item) {
                const maximum = row.querySelector(
                  'input[name="editmaxbid_' + number + '"]',
                )?.value;
                return step === "verify" &&
                  status === "scheduled" &&
                  maximum === bid &&
                  clean(next.cells[2]) === bid &&
                  /\bUSD\b/i.test(clean(next.cells[3]))
                  ? "scheduled"
                  : "exists";
              }
              continue;
            }
            if (columns && polling) {
              const ids = cells[columns.id]?.match(/\b[0-9]{9,15}\b/g);
              if (ids?.length === 1 && cells[columns.state]) {
                record(
                  ids[0],
                  statusOf(
                    cells[columns.state],
                    columns.time < 0 ? undefined : (cells[columns.time] ?? ""),
                  ),
                );
              } else if (cells.length >= 3 && cells.some(Boolean)) {
                return "unknown";
              }
              continue;
            }
            if (!columns || !cells[columns.id]?.split(/\D+/).includes(item))
              continue;
            const price = cells[columns.amount]
              ?.replace(/^(?:USD|US)?\s*\$?\s*/i, "")
              .replace(/\s*USD$/i, "");
            // Compare both exact USD displays without accepting arbitrary separators.
            const grouped = bid.replace(/\B(?=(?:\d{3})+\.)/g, ",");
            return cells[columns.state]?.toUpperCase() === "SCHEDULED" &&
              (price === bid || price === grouped)
              ? "scheduled"
              : "exists";
          }
        }
        const text = document.body.innerText;
        if (!polling && text.split(/\D+/).includes(item)) return "exists";
        if (polling) {
          for (const field of edits) {
            const id = field.name.slice("editmaxbid_".length);
            if (!/^\d{9,15}$/.test(id)) return "unknown";
            // Only unlabelled tables need this fallback. Re-reading OUTBID
            // without the end time would contradict an ended row's loss.
            if (!labelled.has(field.closest("table"))) {
              const row = field.closest("tr");
              const statuses = Array.from(row?.cells || [], (cell) =>
                statusOf(clean(cell)),
              ).filter(
                (status) => status === "scheduled" || status === "outbid",
              );
              if (!row) return "unknown";
              record(
                id,
                statuses.length === 1 && row.cells[0]?.rowSpan !== 2
                  ? statuses[0]
                  : "check",
              );
            }
            if (!entries[id]) return "unknown";
          }
          if (Object.keys(entries).length) recognized = true;
        }
        if (!recognized) return "unknown";

        // An absent item on one page or in one group says nothing about other bids.
        // Do not follow account links or submit filters to try to find out.
        if (
          document.querySelector(
            '[rel~="next" i], [rel~="prev" i], .pagination, .pager, [aria-label*="pagination" i]',
          ) ||
          /\bpage\s*\d+\s*(?:of|\/)\s*(?:[2-9]|\d{2,})\b/i.test(text)
        )
          return "unknown";
        for (const el of document.querySelectorAll(
          "a[href], button, input, select",
        )) {
          const label =
            el.getAttribute("aria-label") ||
            el.title ||
            el.innerText ||
            el.value ||
            "";
          if (
            /^(?:next|prev(?:ious)?)(?: page)?\b|^(?:»|«|›|‹|>>|<<)$/i.test(
              label.trim(),
            )
          )
            return "unknown";
          if (
            el.tagName === "A" &&
            /[?&](?:page|p|offset|start|group|filter)=/i.test(el.search)
          )
            return "unknown";
          if (
            /^(?:page|offset|group|groupid|filter)$/i.test(el.name) &&
            !el.form?.querySelector('[name="itemid"]')
          )
            return "unknown";
        }
        return polling ? entries : "clear";
      },
      { item: input.item, bid: input.bid, step: input.step },
    );

  const main = await read();
  if (input.step !== "poll" || main === "unknown") return main;
  // Either server can win. A single-server account only has the main
  // result. Recognize the mirror by its address even if its label changes.
  const pending = Object.keys(main).filter((id) =>
    ["lost", "check"].includes(main[id]),
  );
  const mirror = snipes + "?mirror=2";
  const links = await page
    .locator("a[href]")
    .evaluateAll(
      (els, path) =>
        els
          .filter(
            (a) => a.pathname === path && /[?&]mirror=2(?:&|$)/i.test(a.search),
          )
          .map((a) => a.href),
      new URL(snipes).pathname,
    );
  const result = { items: main, mirror: links.includes(mirror) };
  if (!pending.length || !links.length) return result;

  // Only visit the fixed read-only URL. If the mirror is unavailable,
  // leave those outcomes unconfirmed without losing other main results.
  let other = {};
  // Leave time for the 8-second navigation within the 40-second CLI call.
  if (result.mirror && Date.now() - started < 28000) {
    try {
      await page.goto(mirror, { waitUntil: "domcontentloaded", timeout: 8000 });
      if (page.url() === mirror) {
        const rows = await read();
        if (rows !== "unknown") other = rows;
      }
    } catch {
      // A timeout or navigation error says nothing about the auction.
    }
  }
  for (const id of pending) {
    if (other[id] === "won") main[id] = "won";
    else if (other[id] !== "lost") main[id] = "check";
  }
  return result;
};
