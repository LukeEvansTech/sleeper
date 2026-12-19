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
    const destination = input.step === "inspect" ? login : add;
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
    await button.click();
    await page.waitForLoadState("domcontentloaded");
    return posted && new URL(page.url()).origin === origin;
  };

  if (input.step === "add") {
    await page.goto(add, { waitUntil: "domcontentloaded" });
    if (page.url() !== add) return "unknown";
    const item = page.locator('input[name="itemid"]');
    const bid = page.locator('input[name="maxbid"]');
    await item.fill(input.item);
    await bid.fill(input.bid);
    if (
      (await item.inputValue()) !== input.item ||
      (await bid.inputValue()) !== input.bid
    )
      return "unknown";
    const button = page.getByRole("button", { name: "Add", exact: true });
    return (await submit(add, button)) ? "submitted" : "unknown";
  }

  await page.goto(origin + "/main/index.php", {
    waitUntil: "domcontentloaded",
  });
  if (new URL(page.url()).origin !== origin) return "unknown";
  const button = page
    .locator('form[action="' + login + '"] input[type="submit"]')
    .first();
  if (!(await submit(login, button))) return "unknown";
  return page.evaluate(
    ({ item, bid }) => {
      // Read the Bid column, never Current bid, a title or a confirmation banner.
      const clean = (cell) => cell?.innerText.trim().replace(/\s+/g, " ") || "";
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
          if (!columns || !cells[columns.id]?.split(/\D+/).includes(item))
            continue;
          const price = cells[columns.amount]
            ?.replace(/^(?:USD|US)?\s*\$?\s*/i, "")
            .replace(/\s*USD$/i, "");
          return cells[columns.state]?.toUpperCase() === "SCHEDULED" &&
            price === bid
            ? "scheduled"
            : "exists";
        }
      }
      if (document.body.innerText.split(/\D+/).includes(item)) return "exists";
      return recognized ? "clear" : "unknown";
    },
    { item: input.item, bid: input.bid },
  );
};
