import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import DepartmentsPage from "@/app/settings/departments/page";
import RolesPage from "@/app/settings/roles/page";
import UsersPage from "@/app/settings/users/page";

import { department, departments, fail, mockApi, ok, permissions as permissionCodes, role, user } from "./admin-helpers";

let pathname = "/settings/users";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const MANAGE = ["users.manage", "departments.manage", "roles.manage"];

const page = (total: number, p = 1) => ({ page: p, page_size: 20, total });

describe("使用者管理頁 /settings/users", () => {
  beforeEach(() => {
    pathname = "/settings/users";
    permissions = [...MANAGE];
  });

  it("渲染標題、分頁切換與使用者表格（沒有資料時不放假資料）", async () => {
    mockApi({
      "GET /api/v1/users": () =>
        ok(
          [
            user(),
            user({ id: "u-2", employee_no: "E0002", username: "李小華", status: "disabled", sso_bound: true }),
          ],
          page(2),
        ),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
    });
    render(<UsersPage />);

    expect(screen.getByRole("heading", { level: 1, name: "使用者管理" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "管理分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/settings/users");
    expect(within(tabs).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "/settings/users",
      "/settings/departments",
      "/settings/roles",
      "/settings/security",
    ]);

    const table = await screen.findByRole("table", { name: "使用者列表" });
    expect(within(table).getByText("E0001")).toBeInTheDocument();
    expect(within(table).getByText("王小明")).toBeInTheDocument();
    const pills = [...table.querySelectorAll('[data-slot="pill"]')].map((el) => el.textContent);
    expect(pills).toEqual(["Developer", "啟用", "Developer", "停用", "SSO"]);
    expect(screen.getByRole("navigation", { name: "分頁" })).toHaveTextContent("共 2 筆");
  });

  it("沒有使用者時顯示空狀態", async () => {
    mockApi({
      "GET /api/v1/users": () => ok([], page(0)),
      "GET /api/v1/departments": () => ok([]),
      "GET /api/v1/roles": () => ok([]),
    });
    render(<UsersPage />);
    expect(await screen.findByText("沒有符合條件的使用者")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("沒有權限時顯示後端的錯誤訊息", async () => {
    mockApi({
      "GET /api/v1/users": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
      "GET /api/v1/departments": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
      "GET /api/v1/roles": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
    });
    render(<UsersPage />);
    expect(await screen.findByText("無法載入使用者")).toBeInTheDocument();
    expect(screen.getAllByText("沒有執行此操作的權限").length).toBeGreaterThan(0);
  });

  it("搜尋與狀態篩選會帶進查詢參數，並可換頁", async () => {
    const api = mockApi({
      "GET /api/v1/users": ({ url }) =>
        ok([user()], page(45, Number(url.searchParams.get("page")))),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
    });
    const u = userEvent.setup();
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });

    await u.type(screen.getByLabelText("搜尋"), "王");
    await u.selectOptions(screen.getByLabelText("狀態"), "disabled");
    await u.click(screen.getByRole("button", { name: "搜尋" }));
    await waitFor(() => {
      const last = api.calls.filter((c) => c.key === "GET /api/v1/users").at(-1)!;
      expect(last.url.searchParams.get("q")).toBe("王");
      expect(last.url.searchParams.get("status")).toBe("disabled");
    });

    await u.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => {
      const last = api.calls.filter((c) => c.key === "GET /api/v1/users").at(-1)!;
      expect(last.url.searchParams.get("page")).toBe("2");
    });
  });

  it("建立使用者：填表送出 POST，成功後顯示訊息並重新載入", async () => {
    const created = user({ id: "u-9", employee_no: "E0009", username: "新同事" });
    const api = mockApi({
      "GET /api/v1/users": () => ok([user()], page(1)),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role(), role({ id: "r-2", code: "developer", name: "Developer" })]),
      "POST /api/v1/users": () => ok(created, {}, 201),
    });
    const u = userEvent.setup();
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });

    await u.click(screen.getByRole("button", { name: "新增使用者" }));
    const dialog = screen.getByRole("dialog", { name: "新增使用者" });
    await u.type(within(dialog).getByLabelText("員工編號"), "E0009");
    await u.type(within(dialog).getByLabelText("姓名"), "新同事");
    await u.type(within(dialog).getByLabelText("Email"), "new@example.com");
    await u.selectOptions(within(dialog).getByLabelText("部門"), "d-it");
    await u.click(within(dialog).getByRole("checkbox", { name: "Developer" }));
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));

    await screen.findByText("已建立 新同事");
    const post = api.calls.find((c) => c.key === "POST /api/v1/users")!;
    expect(JSON.parse(post.body!)).toMatchObject({
      employee_no: "E0009",
      username: "新同事",
      email: "new@example.com",
      department_id: "d-it",
      role_codes: ["developer"],
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("解除 SSO 要在頁面內二次確認，確認後才送出", async () => {
    const api = mockApi({
      "GET /api/v1/users": () => ok([user({ sso_bound: true })], page(1)),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
      "POST /api/v1/users/u-1/unbind-sso": () => ok(user({ sso_bound: false })),
    });
    const u = userEvent.setup();
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });

    await u.click(screen.getByRole("button", { name: "解除 SSO" }));
    const confirm = screen.getByRole("alertdialog");
    expect(confirm).toHaveTextContent("確定要解除 王小明（E0001）的 SSO 綁定嗎？");
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);

    await u.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);

    await u.click(screen.getByRole("button", { name: "解除 SSO" }));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確認解除綁定" }));
    await screen.findByText("已解除 王小明 的 SSO 綁定");
    expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("停用使用者要二次確認，送出 status=disabled", async () => {
    const api = mockApi({
      "GET /api/v1/users": () => ok([user()], page(1)),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
      "PATCH /api/v1/users/u-1": () => ok(user({ status: "disabled" })),
    });
    const u = userEvent.setup();
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });
    await u.click(screen.getByRole("button", { name: "停用" }));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確認停用" }));
    await screen.findByText("已停用 王小明");
    const patch = api.calls.find((c) => c.method === "PATCH")!;
    expect(JSON.parse(patch.body!)).toEqual({ status: "disabled" });
  });

  it("匯入 CSV：上傳檔案送出文字本文，失敗時列出行號", async () => {
    const api = mockApi({
      "GET /api/v1/users": () => ok([user()], page(1)),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
      "POST /api/v1/users/import": () =>
        fail(409, "CONFLICT", "員工編號、帳號名稱或 email 重複，整批未匯入", [
          { row: 3, field: "employee_no", message: "員工編號已存在" },
        ]),
    });
    const u = userEvent.setup();
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });

    await u.click(screen.getByRole("button", { name: "匯入 CSV" }));
    const dialog = screen.getByRole("dialog", { name: "匯入 CSV" });
    const csv = "employee_no,username,email,department_code,roles\nE1,甲,a@example.com,it,\n";
    const file = new File([csv], "users.csv", { type: "text/csv" });
    await u.upload(within(dialog).getByLabelText("CSV 檔案"), file);
    await u.click(within(dialog).getByRole("button", { name: "匯入" }));

    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("整批未匯入");
    expect(alert).toHaveTextContent("第 3 行");
    expect(alert).toHaveTextContent("員工編號已存在");
    const post = api.calls.find((c) => c.key === "POST /api/v1/users/import")!;
    expect(post.body).toBe(csv);
  });
});

describe("部門管理頁 /settings/departments", () => {
  beforeEach(() => {
    pathname = "/settings/departments";
    permissions = [...MANAGE];
  });

  it("渲染階層列表，下層縮排、人數靠右", async () => {
    mockApi({ "GET /api/v1/departments": () => ok(departments) });
    render(<DepartmentsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "部門管理" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "部門階層" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[2]!).getByText("資訊部")).toHaveStyle({ paddingLeft: "20px" });
    expect(within(rows[2]!).getByText("12")).toHaveClass("text-right");
  });

  it("沒有部門時顯示空狀態", async () => {
    mockApi({ "GET /api/v1/departments": () => ok([]) });
    render(<DepartmentsPage />);
    expect(await screen.findByText("尚未建立任何部門")).toBeInTheDocument();
  });

  it("新增下層部門：預選上層，送出 POST，重複代碼顯示錯誤", async () => {
    let attempt = 0;
    const api = mockApi({
      "GET /api/v1/departments": () => ok(departments),
      "POST /api/v1/departments": () =>
        ++attempt === 1
          ? fail(409, "CONFLICT", "部門代碼已被使用")
          : ok(department({ id: "d-new", code: "qa", name: "品保部", parent_id: "d-it", depth: 2 }), {}, 201),
    });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });

    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "新增下層" }));
    const dialog = screen.getByRole("dialog", { name: "新增部門" });
    expect(within(dialog).getByLabelText("上層部門")).toHaveValue("d-it");
    await u.type(within(dialog).getByLabelText("部門名稱"), "品保部");
    await u.type(within(dialog).getByLabelText("部門代碼"), "qa");
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("部門代碼已被使用");

    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    await screen.findByText("已建立部門 品保部");
    const bodies = api.calls.filter((c) => c.method === "POST").map((c) => JSON.parse(c.body!));
    expect(bodies[1]).toEqual({ code: "qa", name: "品保部", parent_id: "d-it" });
  });

  it("編輯部門時，上層下拉不含自己與下層", async () => {
    mockApi({ "GET /api/v1/departments": () => ok(departments) });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });
    await u.click(within(within(table).getAllByRole("row")[1]!).getByRole("button", { name: "編輯" }));
    const dialog = screen.getByRole("dialog", { name: "編輯部門" });
    const options = within(within(dialog).getByLabelText("上層部門")).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["（頂層）"]);
  });
});

describe("部門主管（#81）", () => {
  beforeEach(() => {
    pathname = "/settings/departments";
    permissions = [...MANAGE, "users.read"];
  });

  const withManager = [
    department({ manager: { id: "u-1", employee_no: "E0001", username: "王小明" } }),
    departments[1]!,
  ];
  const userList = [
    user(),
    user({ id: "u-2", employee_no: "E0002", username: "李小華" }),
    user({ id: "u-3", employee_no: "E0003", username: "已離職", status: "disabled" }),
  ];
  const usersRoute = () => ok(userList, { page: 1, page_size: 100, total: 3 });

  it("表格有「主管」欄：有值顯示姓名與員工編號，沒有顯示「—」", async () => {
    mockApi({ "GET /api/v1/departments": () => ok(withManager) });
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });
    const rows = within(table).getAllByRole("row");
    expect(within(table).getByRole("columnheader", { name: "主管" })).toBeInTheDocument();
    expect(within(rows[1]!).getByText("王小明")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("E0001")).toHaveClass("data");
    expect(within(rows[2]!).getByText("—")).toBeInTheDocument();
  });

  it("編輯選主管：停用的使用者不在選項；送出 manager_user_id", async () => {
    const api = mockApi({
      "GET /api/v1/departments": () => ok(withManager),
      "GET /api/v1/users": usersRoute,
      "PATCH /api/v1/departments/d-it": () => ok(department({ id: "d-it", manager: { id: "u-2", employee_no: "E0002", username: "李小華" } })),
    });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });
    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "編輯" }));
    const dialog = screen.getByRole("dialog", { name: "編輯部門" });
    const select = within(dialog).getByLabelText("主管");
    await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(3));
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "（不設定）",
      "王小明（E0001）",
      "李小華（E0002）",
    ]);
    expect(api.calls.find((c) => c.key === "GET /api/v1/users")!.url.searchParams.get("page_size")).toBe("100");

    await u.selectOptions(select, "u-2");
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    await screen.findByText("已更新部門 總公司");
    expect(JSON.parse(api.calls.find((c) => c.method === "PATCH")!.body!)).toMatchObject({ manager_user_id: "u-2" });
  });

  it("清除主管送 null；沒改主管就不送這個欄位", async () => {
    const api = mockApi({
      "GET /api/v1/departments": () => ok(withManager),
      "GET /api/v1/users": usersRoute,
      "PATCH /api/v1/departments/d-root": () => ok(department()),
    });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });

    await u.click(within(within(table).getAllByRole("row")[1]!).getByRole("button", { name: "編輯" }));
    let dialog = screen.getByRole("dialog", { name: "編輯部門" });
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    await screen.findByText("已更新部門 總公司");
    expect(JSON.parse(api.calls.find((c) => c.method === "PATCH")!.body!)).not.toHaveProperty("manager_user_id");

    await u.click(within(within(await screen.findByRole("table", { name: "部門階層" })).getAllByRole("row")[1]!).getByRole("button", { name: "編輯" }));
    dialog = screen.getByRole("dialog", { name: "編輯部門" });
    await u.selectOptions(within(dialog).getByLabelText("主管"), "");
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(api.calls.filter((c) => c.method === "PATCH")).toHaveLength(2));
    expect(JSON.parse(api.calls.filter((c) => c.method === "PATCH")[1]!.body!)).toMatchObject({ manager_user_id: null });
  });

  it("409：顯示後端訊息", async () => {
    mockApi({
      "GET /api/v1/departments": () => ok(withManager),
      "GET /api/v1/users": usersRoute,
      "PATCH /api/v1/departments/d-it": () => fail(409, "CONFLICT", "停用的使用者不能設為部門主管"),
    });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });
    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "編輯" }));
    const dialog = screen.getByRole("dialog", { name: "編輯部門" });
    const select = within(dialog).getByLabelText("主管");
    await waitFor(() => expect(within(select).getAllByRole("option").length).toBeGreaterThan(1));
    await u.selectOptions(select, "u-2");
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("停用的使用者不能設為部門主管");
  });

  it("沒有 users.read：唯讀顯示目前主管，不查使用者", async () => {
    permissions = [...MANAGE];
    const api = mockApi({ "GET /api/v1/departments": () => ok(withManager) });
    const u = userEvent.setup();
    render(<DepartmentsPage />);
    const table = await screen.findByRole("table", { name: "部門階層" });
    await u.click(within(within(table).getAllByRole("row")[1]!).getByRole("button", { name: "編輯" }));
    const dialog = screen.getByRole("dialog", { name: "編輯部門" });
    expect(within(dialog).queryByLabelText("主管")).not.toBeInTheDocument();
    expect(within(dialog).getByText("王小明（E0001）")).toBeInTheDocument();
    expect(api.calls.some((c) => c.key === "GET /api/v1/users")).toBe(false);
  });
});

describe("角色權限頁 /settings/roles", () => {
  beforeEach(() => {
    pathname = "/settings/roles";
    permissions = [...MANAGE];
  });

  const roles = [
    role(),
    role({ id: "r-2", code: "qa", name: "品管", builtin: false, permissions: ["projects.read", "users.read"], user_count: 0 }),
  ];

  it("渲染角色列表，內建角色標示唯讀且沒有刪除鈕", async () => {
    mockApi({
      "GET /api/v1/roles": () => ok(roles),
      "GET /api/v1/permissions": () => ok(permissionCodes),
    });
    render(<RolesPage />);

    expect(screen.getByRole("heading", { level: 1, name: "角色權限" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "角色列表" });
    const [, builtinRow, customRow] = within(table).getAllByRole("row");
    expect(within(builtinRow!).getByText("內建・唯讀")).toBeInTheDocument();
    expect(within(builtinRow!).queryByRole("button", { name: "刪除" })).not.toBeInTheDocument();
    expect(within(customRow!).getByText("自訂")).toBeInTheDocument();
    expect(within(customRow!).getByRole("button", { name: "刪除" })).toBeInTheDocument();
  });

  it("內建角色的權限勾選是唯讀的", async () => {
    mockApi({
      "GET /api/v1/roles": () => ok(roles),
      "GET /api/v1/permissions": () => ok(permissionCodes),
    });
    const u = userEvent.setup();
    render(<RolesPage />);
    const table = await screen.findByRole("table", { name: "角色列表" });
    await u.click(within(within(table).getAllByRole("row")[1]!).getByRole("button", { name: "檢視權限" }));

    const dialog = screen.getByRole("dialog", { name: "內建角色權限" });
    expect(dialog).toHaveTextContent("內建角色唯讀");
    const boxes = within(dialog).getAllByRole("checkbox");
    expect(boxes).toHaveLength(3);
    boxes.forEach((box) => expect(box).toBeDisabled());
    expect(within(dialog).getByRole("checkbox", { name: /projects\.read/ })).toBeChecked();
    expect(within(dialog).queryByRole("button", { name: "儲存" })).not.toBeInTheDocument();
  });

  it("沒有角色時顯示空狀態", async () => {
    mockApi({
      "GET /api/v1/roles": () => ok([]),
      "GET /api/v1/permissions": () => ok([]),
    });
    render(<RolesPage />);
    expect(await screen.findByText("尚未有任何角色")).toBeInTheDocument();
  });

  it("新增自訂角色：勾選權限後送出", async () => {
    const api = mockApi({
      "GET /api/v1/roles": () => ok(roles),
      "GET /api/v1/permissions": () => ok(permissionCodes),
      "POST /api/v1/roles": () =>
        ok(role({ id: "r-3", code: "auditor_lite", name: "輕量稽核", builtin: false, permissions: ["users.read"] }), {}, 201),
    });
    const u = userEvent.setup();
    render(<RolesPage />);
    await screen.findByRole("table", { name: "角色列表" });

    await u.click(screen.getByRole("button", { name: "新增自訂角色" }));
    const dialog = screen.getByRole("dialog", { name: "新增自訂角色" });
    await u.type(within(dialog).getByLabelText("角色名稱"), "輕量稽核");
    await u.type(within(dialog).getByLabelText("角色代碼"), "auditor_lite");
    await u.click(within(dialog).getByRole("checkbox", { name: /users\.read/ }));
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));

    await screen.findByText("已建立角色 輕量稽核");
    const post = api.calls.find((c) => c.key === "POST /api/v1/roles")!;
    expect(JSON.parse(post.body!)).toEqual({
      code: "auditor_lite",
      name: "輕量稽核",
      permission_codes: ["users.read"],
    });
  });

  it("編輯自訂角色：改權限呼叫 /roles/{id}/permissions", async () => {
    const api = mockApi({
      "GET /api/v1/roles": () => ok(roles),
      "GET /api/v1/permissions": () => ok(permissionCodes),
      "POST /api/v1/roles/r-2/permissions": () => ok(roles[1]),
    });
    const u = userEvent.setup();
    render(<RolesPage />);
    const table = await screen.findByRole("table", { name: "角色列表" });
    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "編輯" }));
    const dialog = screen.getByRole("dialog", { name: "編輯角色" });
    await u.click(within(dialog).getByRole("checkbox", { name: /users\.read/ })); // 取消勾選
    await u.click(within(dialog).getByRole("checkbox", { name: /projects\.create/ }));
    await u.click(within(dialog).getByRole("button", { name: "儲存" }));
    await screen.findByText("已更新角色 品管");
    const post = api.calls.find((c) => c.key === "POST /api/v1/roles/r-2/permissions")!;
    expect(JSON.parse(post.body!)).toEqual({ permission_codes: ["projects.read", "projects.create"] });
    expect(api.calls.some((c) => c.method === "PATCH")).toBe(false); // 名稱沒改就不送
  });

  it("刪除自訂角色要二次確認；有使用者指派時顯示後端拒絕原因", async () => {
    const api = mockApi({
      "GET /api/v1/roles": () => ok(roles),
      "GET /api/v1/permissions": () => ok(permissionCodes),
      "DELETE /api/v1/roles/r-2": () => fail(409, "CONFLICT", "還有 2 位使用者被指派這個角色，請先移除指派"),
    });
    const u = userEvent.setup();
    render(<RolesPage />);
    const table = await screen.findByRole("table", { name: "角色列表" });
    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "刪除" }));
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確認刪除" }));
    expect(await screen.findByText("還有 2 位使用者被指派這個角色，請先移除指派")).toBeInTheDocument();
    expect(api.calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
  });
});

describe("沒有管理權限時隱藏操作按鈕", () => {
  it("使用者頁：只有 users.read 看不到新增、匯入、編輯、停用", async () => {
    pathname = "/settings/users";
    permissions = ["users.read"];
    mockApi({
      "GET /api/v1/users": () => ok([user({ sso_bound: true })], page(1)),
      "GET /api/v1/departments": () => ok(departments),
      "GET /api/v1/roles": () => ok([role()]),
    });
    render(<UsersPage />);
    await screen.findByRole("table", { name: "使用者列表" });
    for (const name of ["新增使用者", "匯入 CSV", "編輯", "停用", "解除 SSO"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByRole("columnheader", { name: "操作" })).not.toBeInTheDocument();
  });

  it("部門頁：沒有 departments.manage 看不到新增與編輯", async () => {
    pathname = "/settings/departments";
    permissions = ["departments.read"];
    mockApi({ "GET /api/v1/departments": () => ok(departments) });
    render(<DepartmentsPage />);
    await screen.findByRole("table", { name: "部門階層" });
    expect(screen.queryByRole("button", { name: "新增部門" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "編輯" })).not.toBeInTheDocument();
  });

  it("角色頁：沒有 roles.manage 只能檢視權限，不能新增或刪除", async () => {
    pathname = "/settings/roles";
    permissions = ["roles.read"];
    mockApi({
      "GET /api/v1/roles": () => ok([role(), role({ id: "r-2", code: "qa", name: "品管", builtin: false })]),
      "GET /api/v1/permissions": () => ok(permissionCodes),
    });
    const u = userEvent.setup();
    render(<RolesPage />);
    const table = await screen.findByRole("table", { name: "角色列表" });
    expect(screen.queryByRole("button", { name: "新增自訂角色" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "刪除" })).not.toBeInTheDocument();
    await u.click(within(within(table).getAllByRole("row")[2]!).getByRole("button", { name: "檢視權限" }));
    const dialog = screen.getByRole("dialog", { name: "角色權限" });
    expect(within(dialog).queryByRole("button", { name: "儲存" })).not.toBeInTheDocument();
  });
});
