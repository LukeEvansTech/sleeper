// Executed by Playwright CLI in an ephemeral session with page scripts disabled.
async (page) => {
  const input = /* input */ null;
  const origin = "https://www.gixen.com";
  const login = origin + "/main/home_1.php";
  const add = origin + "/autosnipe.php";
  page.setDefaultTimeout(8000);
  await page.unrouteAll();
  let posted = false;
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const destination = input.step === "add" ? add : login;
    if (
      request.resourceType() !== "document" ||
      url.origin !== origin ||
      (request.method() !== "GET" && request.url() !== destination)
    ) {
      await route.abort();
      return;
    }
    if (request.method() === "POST") {
      const fields = new URL(origin + "/?" + request.postData()).searchParams;
      const matches = (name, expected) =>
        fields.getAll(name).length === 1 && fields.get(name) === expected;
      if (
        posted ||
        !matches("username", input.username) ||
        !matches("password", input.password) ||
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
    const controls = [user, password, button];
    if (target === add) {
      controls.push(
        page.locator('[name="itemid"]'),
        page.locator('[name="maxbid"]'),
      );
    }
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
    await user.fill(input.username);
    await password.fill(input.password);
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
  }
  return page.evaluate(
    ({ item, bid, step }) => {
      // Read the Bid column, never Current bid, a title or a confirmation banner.
      const clean = (cell) => cell?.innerText.trim().replace(/\s+/g, " ") || "";
      const polling = step === "poll";
      const entries = {};
      const statusOf = (value) => {
        const status = value?.toLowerCase();
        return ["scheduled", "won", "lost", "outbid"].includes(status)
          ? status
          : "check";
      };
      // Some layouts put the item number in the row's edit controls.
      for (const field of document.querySelectorAll(
        'input[name^="editmaxbid_"]',
      )) {
        const id = field.name.slice("editmaxbid_".length);
        if (!/^[0-9]{9,15}$/.test(id)) return "unknown";
        if (!polling && id === item && step === "inspect") return "exists";
        const row = field.closest("tr");
        const statuses = Array.from(row?.cells || [], (cell) =>
          statusOf(clean(cell)),
        ).filter((status) => status !== "check");
        entries[id] = statuses.length === 1 ? statuses[0] : "check";
      }
      let recognized = false;
      for (const table of document.querySelectorAll("table")) {
        let columns;
        for (const row of table.rows) {
          const cells = Array.from(row.cells, clean);
          const index = (pattern) => cells.findIndex((v) => pattern.test(v));
          const id = index(/^(ebay )?item (number|#)$/i);
          const amount = index(/^(your |max )?bid$/i);
          const state = index(/^status$/i);
          if (id >= 0 && amount >= 0 && state >= 0) {
            columns = { id, amount, state };
            recognized = true;
            continue;
          }
          if (columns && polling) {
            const ids = cells[columns.id]?.match(/\b[0-9]{9,15}\b/g);
            if (ids?.length === 1 && cells[columns.state]) {
              entries[ids[0]] = statusOf(cells[columns.state]);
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
      if (polling && Object.keys(entries).length) recognized = true;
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
};
