import { expect, test } from "@playwright/test";
import { api, open, signIn, workspaceUrl } from "../lib";
import { DEPARTMENTS, EMPLOYEES } from "../personas";

/**
 * What each department needs to do its own work. These state what an enterprise expects: a department's
 * head and staff can open their own workspace, without getting everything else in the company.
 */
test.describe("Each department can work in its own workspace", () => {
  for (const department of DEPARTMENTS) {
    const people = EMPLOYEES.filter((item) => item.department === department.name);
    test(`${department.name}: all three people hold what their workspace needs`, async () => {
      const blocked: string[] = [];
      for (const employee of people) {
        const me = await api(employee.key, "GET", "/me");
        const permissions: string[] = me.permissions ?? [];
        if (!permissions.includes("*") && !permissions.includes(department.permission)) blocked.push(`${employee.name} (${employee.role})`);
      }
      expect(blocked, `blocked from ${department.workspace}, which needs ${department.permission}`).toEqual([]);
    });
  }

  test("the head of Sales cannot open Finance or IT", async ({ browser }) => {
    const arjun = await signIn(browser, "arjun");
    for (const workspace of ["finance-accounting", "it-infrastructure"]) {
      await open(arjun.page, workspaceUrl(workspace));
      await expect(arjun.page.locator("main")).not.toContainText(/New invoice|Add asset/);
    }
    await arjun.context.close();
  });

  test("an agent sees nothing beyond their own work and Team Chat", async () => {
    const me = await api("rohan", "GET", "/me");
    expect((me.permissions as string[]).sort()).toEqual(["hr:self", "leads:read_own", "leads:write"]);
  });

  test("an agent who opens the Portfolio is refused, keeps their own menu and has a way back", async ({ browser }) => {
    const rohan = await signIn(browser, "rohan");
    await open(rohan.page, "/portfolio?view=finance");
    await expect(rohan.page.locator("main")).toContainText("Portfolio access has not been shared with you");
    const nav = rohan.page.locator("nav");
    await expect(nav.getByRole("link", { name: "Leads" })).toBeVisible();
    await expect(nav.getByRole("link", { name: /Plan and billing|Portfolio access/ })).toHaveCount(0);
    await rohan.page.locator("main").getByRole("link", { name: /^Back to / }).click();
    await expect(rohan.page).not.toHaveURL(/\/portfolio/);
    await rohan.context.close();
  });

  test("an old Business address opens its page for the Owner and says why to anyone else", async ({ browser }) => {
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, "/business/overview");
    await expect(vikram.page).toHaveURL(/view=overview/);
    await expect(vikram.page.locator("main")).toContainText("Business Overview");
    await vikram.context.close();

    const arjun = await signIn(browser, "arjun");
    for (const url of ["/business/overview", "/business/developers", "/settings", "/approvals"]) {
      await open(arjun.page, url);
      await expect(arjun.page.locator("main"), url).toContainText("Business Management is for the Owner and admins");
      await expect(arjun.page.locator("main").getByRole("link", { name: /^Back to / })).toBeVisible();
    }
    await open(arjun.page, "/no-such-page");
    await expect(arjun.page.locator("main")).toContainText("There is no page at this address");
    await expect(arjun.page.locator("nav").getByRole("link", { name: "Leads" })).toBeVisible();
    await arjun.context.close();
  });

  test("Backups & sandbox is listed for the Owner alone, whom the server allows", async ({ browser }) => {
    const vikram = await signIn(browser, "vikram");
    await open(vikram.page, "/business/overview");
    await expect(vikram.page.locator("nav").getByRole("link", { name: "Backups & sandbox" })).toBeVisible();
    await vikram.context.close();

    const shalini = await signIn(browser, "shalini");
    await open(shalini.page, "/business/overview");
    const nav = shalini.page.locator("nav");
    await expect(nav.getByRole("link", { name: "Workspaces" })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Backups & sandbox" })).toHaveCount(0);
    // Opened by address, the page still says who it is for.
    await open(shalini.page, "/business/backups");
    await expect(shalini.page.locator("main")).toContainText("Only the company's Owner");
    await shalini.context.close();
  });

  test("the Finance manager opens the Business pages her role is for, and no others", async ({ browser }) => {
    const meera = await signIn(browser, "meera");
    await open(meera.page, "/business/overview");
    await expect(meera.page).toHaveURL(/view=overview/);
    await expect(meera.page.locator("main")).toContainText("Business Overview");
    const nav = meera.page.locator("nav");
    for (const name of ["Business Overview", "Approvals", "Business Reports"]) await expect(nav.getByRole("link", { name })).toBeVisible();
    for (const name of ["People & Access", "Workspaces", "Audit Logs", "Backups & sandbox", "Developers / API"]) await expect(nav.getByRole("link", { name })).toHaveCount(0);
    await open(meera.page, "/settings?tab=team&workspace=business");
    await expect(meera.page.locator("main")).toContainText("People & Access is for the Owner and admins");
    await meera.context.close();
  });
});
