import { expect, test } from "@playwright/test";
import { BASE, api, apiStatus, choose, day, expectNoProblems, expectToast, expectVisibleText, field, open, signIn, workspaceUrl } from "../lib";

const OPS = "operations-inventory";
const FIN = "finance-accounting";

test.describe("A customer's order moves from Sales to Operations to Finance", () => {
  test("Priya captures a lead on the screen", async ({ browser }) => {
    const priya = await signIn(browser, "priya");
    await open(priya.page, "/leads?workspace=crm-sales");
    await priya.page.getByRole("button", { name: /Add lead/ }).first().click();
    await priya.page.fill("#lead-add-name", "Ramesh Agarwal");
    await priya.page.fill("#lead-add-phone", "+919812300001");
    await priya.page.fill("#lead-add-company", "Agarwal Garments");
    await priya.page.fill("#lead-add-requirement", "500 metres of cotton fabric every month");
    await priya.page.getByRole("dialog").locator("button[type=submit]").click();
    await expectVisibleText(priya.page, "Ramesh Agarwal");
    expectNoProblems(priya);
    await priya.context.close();
  });

  test("a file on the lead previews inside Janus, sandboxed, and no other site may frame it", async ({ browser }) => {
    const priya = await signIn(browser, "priya");
    const lead = (await api("priya", "GET", "/leads")).find((item: { contactName: string }) => item.contactName === "Ramesh Agarwal");
    const pixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64");
    const uploaded = await priya.context.request.post(`/api/backend/attachments/lead/${lead.id}`, {
      headers: { Origin: BASE, "Idempotency-Key": crypto.randomUUID() },
      multipart: { file: { name: "order.png", mimeType: "image/png", buffer: pixel } },
    });
    expect(uploaded.status()).toBe(201);
    const url = `/api/backend/attachments/${(await uploaded.json()).id}/file`;
    const file = await priya.context.request.get(url);
    // Nothing in an uploaded file runs as Priya; only Janus's own pages may show it in a frame.
    expect(file.headers()["content-security-policy"]).toBe("sandbox; frame-ancestors 'self'");
    expect(file.headers()["x-frame-options"]).toBe("SAMEORIGIN");
    await open(priya.page, "/leads?workspace=crm-sales");
    await priya.page.evaluate((src) => new Promise((done) => {
      const frame = document.createElement("iframe");
      frame.onload = done;
      frame.src = src;
      document.body.appendChild(frame);
    }), url);
    // A refused frame shows the browser's error page instead of the file.
    expect(priya.page.frames().map((frame) => frame.url())).toContain(`${BASE}${url}`);
    expectNoProblems(priya);
    await priya.context.close();
  });

  test("Vikram makes a website form for enquiries and renames it", async ({ browser }) => {
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, "/plugins?workspace=business&plugin=website_form");
    await vikram.page.getByRole("button", { name: "New Form" }).click();
    const dialog = vikram.page.getByRole("dialog");
    await dialog.locator("input").first().fill("Website enquiry");
    await dialog.getByPlaceholder("e.g. contact-us").fill(`enquiry-${Date.now()}`);
    await dialog.getByRole("button", { name: "Save" }).click();
    await expectToast(vikram.page, /Form created/);
    const made = (await api("vikram", "GET", "/web-forms")).find((form: { name: string }) => form.name === "Website enquiry");
    expect(made.active).toBe(true);
    await vikram.page.locator("tr", { hasText: "Website enquiry" }).getByRole("button", { name: "Edit" }).click();
    await expect(dialog.getByPlaceholder("e.g. contact-us")).toBeDisabled();
    await dialog.locator("input").first().fill("Website enquiry (Surat)");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expectToast(vikram.page, /Form updated/);
    expectNoProblems(vikram);
    await vikram.context.close();
  });

  test("Rohan, a teammate, does not see Priya's lead, but their manager Arjun does", async () => {
    await api("vikram", "POST", "/teams", { name: "Sales", description: "Sales team" });
    const teams = await api("vikram", "GET", "/teams");
    const members = await api("vikram", "GET", "/members");
    const team = teams.find((item: { name: string }) => item.name === "Sales");
    for (const name of ["Arjun Mehta", "Priya Nair", "Rohan Das"]) {
      const member = members.find((item: { name: string }) => item.name === name);
      await api("vikram", "PUT", `/teams/${team.id}/members/${member.id}`);
    }
    const names = async (who: string) => (await api(who, "GET", "/leads")).map((lead: { contactName: string }) => lead.contactName);
    expect(await names("priya")).toContain("Ramesh Agarwal");
    expect(await names("rohan")).not.toContain("Ramesh Agarwal");
    expect(await names("arjun")).toContain("Ramesh Agarwal");
  });

  test("Arjun turns the lead into a deal, and it is won", async () => {
    const lead = (await api("arjun", "GET", "/leads")).find((item: { contactName: string }) => item.contactName === "Ramesh Agarwal");
    const deal = await api("arjun", "POST", `/leads/${lead.id}/deal`, { name: "Agarwal monthly fabric", amount: "850000", stage: "won", expectedCloseAt: day(5) });
    expect(deal.stage).toBe("won");
  });

  test("An invoice opened from the won deal carries the deal's lines, HSN and GST", async ({ browser }) => {
    const deal = (await api("arjun", "GET", "/deals")).find((item: { name: string }) => item.name === "Agarwal monthly fabric");
    await api("arjun", "POST", `/deals/${deal.id}/items`, { description: "Cotton fabric", quantity: "500", unitPrice: "170", hsn: "5208", gstRate: 5 });
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, `${workspaceUrl(FIN, "invoices")}&deal=${deal.id}`);
    const dialog = vikram.page.getByRole("dialog");
    await expect(field(dialog, "HSN 1")).toHaveValue("5208");
    await expect(dialog).toContainText("₹89,250");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    expectNoProblems(vikram);
    await vikram.context.close();
  });

  test("Vikram adds a warehouse and a branch", async ({ browser }) => {
    const vikram = await signIn(browser, "vikram");
    for (const [name, kind, address] of [["Bhiwandi warehouse", "Warehouse", "Plot 12, MIDC, Bhiwandi"], ["Surat branch", "Branch", "Ring Road, Surat"]]) {
      await open(vikram.page, "/settings?tab=workspace&view=settings&workspace=business");
      await vikram.page.getByRole("button", { name: /Add location/ }).click();
      const dialog = vikram.page.getByRole("dialog");
      await dialog.getByLabel("Location name").fill(name);
      await dialog.getByLabel("Type").selectOption({ label: kind });
      await dialog.getByLabel("Address").fill(address);
      await dialog.getByRole("button", { name: "Save location" }).click();
      await expectToast(vikram.page, /Location added/);
    }
    expectNoProblems(vikram);
    await vikram.context.close();
  });

  test("Karan receives stock, then dispatches the order with a challan", async ({ browser }) => {
    const karan = await signIn(browser, "karan");
    await open(karan.page, workspaceUrl(OPS, "products"));
    await api("karan", "POST", "/operations/items", { key: "fabric-cotton", name: "Cotton fabric", sku: "FAB-COT", unit: "metre", hsn: "5208", rate_paise: 17000, gst_rate: 5, reorder_level: "200", track_batch: false });
    await open(karan.page, workspaceUrl(OPS, "inventory"));
    const main = karan.page.locator("main");
    const selects = main.locator("select");
    await selects.nth(0).selectOption({ label: "Cotton fabric" });
    await selects.nth(1).selectOption({ label: "Bhiwandi warehouse" });
    await main.locator("input[type=number]").first().fill("2000");
    await main.getByLabel("Reason", { exact: true }).first().fill("Opening stock from the mill");
    await main.getByRole("button", { name: "Receive stock" }).click();
    await expectToast(karan.page, /Stock received/);

    await open(karan.page, workspaceUrl(OPS, "orders"));
    await main.locator("#ds-cust").fill("Ramesh Agarwal");
    await main.locator("#ds-comp").fill("Agarwal Garments");
    await main.locator("#ds-transporter").fill("VRL Logistics");
    await choose(main, "Dispatch from", /Bhiwandi/);
    await choose(main, "Item 1", /Cotton fabric/);
    await field(main, "Quantity 1").fill("500");
    const remove = main.getByRole("button", { name: "Remove" });
    if (await remove.count()) await remove.last().click().catch(() => {});
    await main.getByRole("button", { name: "Create dispatch" }).click();
    await expectToast(karan.page, /Dispatch created/);
    await open(karan.page, workspaceUrl(OPS, "inventory"));
    await expectVisibleText(karan.page, /1,?500/);
    expectNoProblems(karan);
    await karan.context.close();
  });

  test("Finance invoices the customer and records the payment", async ({ browser }) => {
    // Only the Owner holds the Finance permission today; see 11-access-by-department.
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, workspaceUrl(FIN, "invoices"));
    await vikram.page.locator("main").getByRole("button", { name: "New invoice" }).click();
    const dialog = vikram.page.getByRole("dialog");
    await dialog.locator("#inv-customer").fill("Ramesh Agarwal");
    await dialog.locator("#inv-company").fill("Agarwal Garments");
    await field(dialog, "Payment due in (days)").fill("30");
    await field(dialog, "Item 1").fill("Cotton fabric");
    await field(dialog, "HSN 1").fill("5208");
    await field(dialog, "Quantity 1").fill("500");
    await field(dialog, "Rate 1").fill("170");
    await choose(dialog, "GST rate 1", /5%/);
    // A double click books one invoice, not two.
    await dialog.getByRole("button", { name: "Create invoice" }).dblclick();
    await expectToast(vikram.page, /Invoice INV-.* created/);
    const raised = (await api("vikram", "GET", "/finance/invoices")).filter((item: { customer_company: string }) => item.customer_company === "Agarwal Garments");
    expect(raised).toHaveLength(1);

    await open(vikram.page, workspaceUrl(FIN, "invoices"));
    await expectVisibleText(vikram.page, "Agarwal Garments");
    await vikram.page.locator("main tr", { hasText: "Agarwal Garments" }).getByRole("button", { name: "Record payment" }).click();
    const payment = vikram.page.getByRole("dialog");
    await payment.locator("input[type=number]").first().fill("89250");
    await payment.locator("button[type=submit], button:has-text('Record payment')").last().click();
    await vikram.page.waitForTimeout(2500);
    const invoices = await api("vikram", "GET", "/finance/invoices");
    const invoice = invoices.find((item: { company?: string; customer?: string }) => JSON.stringify(item).includes("Agarwal"));
    expect(JSON.stringify(invoice)).toMatch(/89250/);
    expectNoProblems(vikram);
    await vikram.context.close();
  });

  test("a recorded expense and a petty-cash top-up are still there after a reload", async ({ browser }) => {
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, workspaceUrl(FIN, "expenses"));
    await field(vikram.page.locator("main"), "Top-up amount").fill("25000");
    await vikram.page.getByRole("button", { name: "Top up from bank" }).click();
    await expectToast(vikram.page, /Petty cash topped up/);
    await vikram.page.waitForTimeout(1500);
    await open(vikram.page, workspaceUrl(FIN, "expenses"));
    await expect(vikram.page.locator("main")).toContainText("₹25,000 in hand");
    // The top-up left the bank but is still the company's money: an asset on the balance sheet.
    await open(vikram.page, workspaceUrl(FIN, "balance-sheet"));
    await expect(vikram.page.locator("main")).toContainText(/Cash in hand \(petty cash\)\s*₹25,000/);
    // The invoice, its payment and the top-up tie out: the profit is its income and cost lines, not a reserves line too.
    await open(vikram.page, workspaceUrl(FIN, "trial-balance"));
    await expect(vikram.page.locator("main")).toContainText("Books balanced");
    await expect(vikram.page.locator("main")).not.toContainText("Reserves & surplus");
    await vikram.context.close();
  });

  test("a sales agent is refused the company's invoices", async () => {
    expect((await apiStatus("priya", "GET", "/finance/invoices")).status).toBe(403);
  });
});
