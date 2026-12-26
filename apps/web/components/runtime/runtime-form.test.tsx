import type { Dsl, RuntimeManifest } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { jsonResponse } from "@/test/helpers";
import { listResponse, makeRecord, manifest, ok, requestsTo, routedFetch, RT } from "@/test/runtime-fixtures";

import { RuntimeFormPage } from "./runtime-form";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const RECORDS = `${RT}/entities/work_request/records`;
const formPage = manifest.pages[1] as Dsl.FormPage;

const users = [
  { id: "u-2", name: "wang", employee_no: "E002", department: { id: "d-1", name: "資訊部" } },
  { id: "u-3", name: "wang2", employee_no: "E003", department: null },
];

function baseRoutes(extra: Record<string, () => Response> = {}) {
  return {
    [`GET ${RT}/directory/users`]: () => ok(users),
    [`GET ${RT}/directory/departments`]: () =>
      ok([
        { id: "d-1", name: "資訊部", parent_id: null, depth: 0 },
        { id: "d-2", name: "系統組", parent_id: "d-1", depth: 1 },
      ]),
    [`GET ${RT}/entities/asset/records`]: () =>
      listResponse([makeRecord({ id: "a-1", values: { name: "筆電" }, display: {} })]),
    ...extra,
  };
}

function renderForm(
  routes: Record<string, () => Response>,
  options: { recordId?: string; manifest?: RuntimeManifest; page?: Dsl.FormPage } = {},
) {
  const fetchImpl = routedFetch(baseRoutes(routes));
  render(
    <RuntimeFormPage
      code="it_request"
      manifest={options.manifest ?? manifest}
      page={options.page ?? formPage}
      recordId={options.recordId}
      clientOptions={clientOptions(fetchImpl)}
    />,
  );
  return fetchImpl;
}

function bodyOf(fetchImpl: ReturnType<typeof vi.fn>, method: string, suffix: string) {
  const call = requestsTo(fetchImpl, method, suffix)[0]!;
  return JSON.parse(call.init.body as string) as Record<string, unknown>;
}

beforeEach(() => {
  router.push.mockClear();
});

describe("RuntimeFormPage（新增）", () => {
  it("sections 渲染成 fieldset，各型別用對應的控制項，必填加 * 與 aria-required", () => {
    renderForm({});
    expect(screen.getByRole("group", { name: "基本資料" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "需求內容" })).toBeInTheDocument();

    const title = screen.getByLabelText(/需求標題/);
    expect(title).toHaveAttribute("type", "text");
    expect(title).toHaveAttribute("maxlength", "200");
    expect(title).toHaveAttribute("aria-required", "true");
    expect(screen.getByText("需求標題", { selector: "label" })).toHaveTextContent("需求標題 *");
    expect(screen.getByText("需求說明", { selector: "label" })).not.toHaveTextContent("*");

    expect(screen.getByLabelText("需求說明").tagName).toBe("TEXTAREA");
    expect(screen.getByLabelText("期望完成日")).toHaveAttribute("type", "date");
    expect(screen.getByLabelText("結案時間")).toHaveAttribute("type", "datetime-local");
    const hours = screen.getByLabelText(/預估工時/);
    expect(hours).toHaveAttribute("type", "number");
    expect(hours).toHaveAttribute("step", "0.1");
    expect(screen.getByLabelText("急件")).toHaveAttribute("type", "checkbox");
    const category = screen.getByLabelText(/需求分類/);
    expect(within(category).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "請選擇",
      "新系統開發",
      "報表需求",
    ]);
    expect(screen.getByLabelText("處理人員")).toHaveAttribute("role", "combobox");
    expect(screen.getByLabelText("相關資產")).toHaveAttribute("role", "combobox");
    expect(screen.getByRole("form", { name: "提出需求" })).toHaveAttribute("novalidate");
  });

  it("頂部顯示自動帶入的資訊；literal 預設值預先填好；current_user 欄位有提示", () => {
    renderForm({});
    expect(screen.getByText(/申請人：王小明・申請部門：資訊部・建立時間：送出時自動記錄/)).toBeInTheDocument();
    expect(screen.getByLabelText("優先級")).toHaveValue("normal");
    expect(screen.getByText("留空時自動帶入你自己")).toBeInTheDocument();
  });

  it("送出 POST：body 不含空欄位，成功後導向 detail 頁", async () => {
    const fetchImpl = renderForm({ [`POST ${RECORDS}`]: () => ok(makeRecord({ id: "r-new" }), 201) });
    await userEvent.type(screen.getByLabelText(/需求標題/), "新需求");
    await userEvent.selectOptions(screen.getByLabelText(/需求分類/), "report");
    await userEvent.type(screen.getByLabelText(/預估工時/), "3.5");
    const submit = screen.getByRole("button", { name: "送出" });
    await userEvent.click(submit);

    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/records")).toHaveLength(1));
    expect(bodyOf(fetchImpl, "POST", "/records")).toEqual({
      title: "新需求",
      category: "report",
      priority: "normal",
      estimated_hours: "3.5",
      urgent: false,
    });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/apps/it_request/request_detail/r-new"));
  });

  it("datetime 送出時轉成帶 offset 的 ISO", async () => {
    const fetchImpl = renderForm({ [`POST ${RECORDS}`]: () => ok(makeRecord({ id: "r-new" }), 201) });
    await userEvent.type(screen.getByLabelText("結案時間"), "2027-01-10T09:30");
    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/records")).toHaveLength(1));
    const closed = bodyOf(fetchImpl, "POST", "/records").closed_at as string;
    expect(closed).toBe(new Date("2027-01-10T09:30").toISOString());
    expect(closed).toMatch(/Z$/);
  });

  it("422：錯誤顯示在對應欄位下；不在表單上的欄位錯誤顯示在頂部", async () => {
    renderForm({
      [`POST ${RECORDS}`]: () =>
        jsonResponse(
          {
            success: false,
            error: {
              code: "VALIDATION_ERROR",
              message: "欄位驗證失敗",
              details: [
                { field: "title", code: "required", message: "請填寫需求標題" },
                { field: "ticket_no", code: "unique", message: "編號已被使用" },
              ],
            },
          },
          422,
        ),
    });
    await userEvent.click(screen.getByRole("button", { name: "送出" }));

    const message = await screen.findByText("請填寫需求標題");
    expect(message).toHaveClass("text-bad");
    const title = screen.getByLabelText(/需求標題/);
    expect(title).toHaveAttribute("aria-invalid", "true");
    expect(title.getAttribute("aria-describedby")).toContain(message.id);

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("ticket_no：編號已被使用");
    expect(alert).not.toHaveTextContent("請填寫需求標題");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("403 等其他錯誤用 FailureNotice 顯示", async () => {
    renderForm({
      [`POST ${RECORDS}`]: () => jsonResponse(apiFail("FORBIDDEN", "你沒有新增這類資料的權限"), 403),
    });
    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有新增這類資料的權限");
  });

  it("送出中按鈕 disabled", async () => {
    let release: (response: Response) => void = () => {};
    renderForm({
      [`POST ${RECORDS}`]: () => new Promise<Response>((resolve) => (release = resolve)) as unknown as Response,
    });
    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "送出" })).toBeDisabled());
    release(ok(makeRecord({ id: "r-new" }), 201));
    await waitFor(() => expect(router.push).toHaveBeenCalled());
  });

  it("user 選擇器：輸入後呼叫 /directory/users?q=，選取後送出該 id", async () => {
    const fetchImpl = renderForm({ [`POST ${RECORDS}`]: () => ok(makeRecord({ id: "r-new" }), 201) });
    await userEvent.type(screen.getByLabelText("處理人員"), "wa");
    const option = await screen.findByRole("option", { name: /wang・E002・資訊部/ });
    const searches = requestsTo(fetchImpl, "GET", "/directory/users");
    expect(searches[searches.length - 1]!.url.searchParams.get("q")).toBe("wa");
    expect(searches[0]!.url.searchParams.get("env")).toBe("test");

    await userEvent.click(option);
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("wang")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/records")).toHaveLength(1));
    expect(bodyOf(fetchImpl, "POST", "/records").assignee).toBe("u-2");
  });

  it("user 選擇器：鍵盤上下鍵與 Enter 選取、Esc 關閉、可清除", async () => {
    renderForm({});
    const input = screen.getByLabelText("處理人員");
    await userEvent.type(input, "wa");
    await screen.findByRole("option", { name: /wang2/ });
    await userEvent.keyboard("{ArrowDown}{ArrowDown}");
    expect(screen.getByRole("option", { name: /wang2/ })).toHaveAttribute("aria-selected", "true");
    expect(input).toHaveAttribute("aria-activedescendant", screen.getByRole("option", { name: /wang2/ }).id);
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("wang2")).toBeInTheDocument();
    expect(router.push).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: /清除/ }));
    const again = screen.getByLabelText("處理人員");
    await userEvent.type(again, "w");
    await screen.findByRole("listbox");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("reference 選擇器：呼叫 /entities/{ref}/records?q=，顯示 title_field，選取後送出 id", async () => {
    const fetchImpl = renderForm({ [`POST ${RECORDS}`]: () => ok(makeRecord({ id: "r-new" }), 201) });
    await userEvent.type(screen.getByLabelText("相關資產"), "筆");
    const option = await screen.findByRole("option", { name: "筆電" });
    const calls = requestsTo(fetchImpl, "GET", "/entities/asset/records");
    const params = calls[calls.length - 1]!.url.searchParams;
    expect(params.get("q")).toBe("筆");
    expect(params.get("page_size")).toBe("20");
    expect(params.get("list_page")).toBeNull();

    await userEvent.click(option);
    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/records")).toHaveLength(1));
    expect(bodyOf(fetchImpl, "POST", "/records").asset).toBe("a-1");
  });

  it("reference 的被參照實體沒有 title_field：不送 q，只列第一頁", async () => {
    const noTitle: RuntimeManifest = {
      ...manifest,
      entities: manifest.entities.map((entity) => (entity.code === "asset" ? { ...entity, title_field: null } : entity)),
    };
    const fetchImpl = renderForm({}, { manifest: noTitle });
    await userEvent.type(screen.getByLabelText("相關資產"), "筆");
    await screen.findByRole("option", { name: "a-1" });
    const calls = requestsTo(fetchImpl, "GET", "/entities/asset/records");
    expect(calls.length).toBeGreaterThan(0);
    for (const call of calls) {
      expect(call.url.searchParams.has("q")).toBe(false);
      expect(call.url.searchParams.get("page_size")).toBe("20");
    }
  });

  it("選擇器的可及性：必填帶 aria-required；選取後顯示可聚焦、被 label 標示的唯讀輸入框", async () => {
    const required: RuntimeManifest = {
      ...manifest,
      entities: manifest.entities.map((entity) =>
        entity.code === "work_request"
          ? {
              ...entity,
              fields: entity.fields.map((field) => (field.code === "asset" || field.code === "requester_dept" ? { ...field, required: true } : field)),
            }
          : entity,
      ),
    };
    renderForm({}, { manifest: required });
    expect(screen.getByRole("combobox", { name: "相關資產" })).toHaveAttribute("aria-required", "true");
    expect(screen.getByLabelText(/需求部門/)).toHaveAttribute("aria-required", "true");

    await userEvent.type(screen.getByLabelText(/相關資產/), "筆");
    await userEvent.click(await screen.findByRole("option", { name: "筆電" }));
    const selected = screen.getByLabelText(/相關資產/);
    expect(selected.tagName).toBe("INPUT");
    expect(selected).toHaveAttribute("readonly");
    expect(selected).toHaveValue("筆電");
    expect(selected).toHaveAttribute("aria-required", "true");
    selected.focus();
    expect(selected).toHaveFocus();
  });

  it("reference 對被參照實體沒有 read 權限：停用並顯示「沒有權限選擇」", () => {
    const page: Dsl.FormPage = { ...formPage, sections: [{ title: "其他", fields: ["vault_ref"] }] };
    renderForm({}, { page });
    const input = screen.getByLabelText("保管項目");
    expect(input).toBeDisabled();
    expect(input).toHaveAttribute("placeholder", "沒有權限選擇");
  });

  it("department 欄位用 select，依階層縮排", async () => {
    renderForm({});
    const select = screen.getByLabelText("需求部門");
    await within(select).findByRole("option", { name: "資訊部" });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "（不指定）",
      "資訊部",
      "　系統組",
    ]);
  });

  it("沒有 create 權限：顯示沒有權限，不渲染表單", () => {
    const readOnly: RuntimeManifest = {
      ...manifest,
      entities: manifest.entities.map((entity) =>
        entity.code === "work_request" ? { ...entity, actions: ["read"] } : entity,
      ),
    };
    renderForm({}, { manifest: readOnly });
    expect(screen.getByRole("alert")).toHaveTextContent("你沒有新增這類資料的權限");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });
});

describe("RuntimeFormPage（編輯）", () => {
  const GET_ONE = `GET ${RECORDS}/r-1`;
  const PATCH = `PATCH ${RECORDS}/r-1`;

  it("先 GET 記錄填入表單，只送出有改的欄位（PATCH），成功後導向 detail 頁", async () => {
    const fetchImpl = renderForm(
      { [GET_ONE]: () => ok(makeRecord()), [PATCH]: () => ok(makeRecord()) },
      { recordId: "r-1" },
    );
    const title = await screen.findByLabelText(/需求標題/);
    expect(title).toHaveValue("申請新電腦");
    expect(screen.getByLabelText(/預估工時/)).toHaveValue(12.5);
    expect(screen.getByLabelText("期望完成日")).toHaveValue("2027-01-10");
    expect(screen.getByDisplayValue("wang")).toBeInTheDocument();
    expect(screen.queryByText(/建立時間：送出時自動記錄/)).not.toBeInTheDocument();

    await userEvent.clear(title);
    await userEvent.type(title, "新標題");
    await userEvent.clear(screen.getByLabelText(/預估工時/));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(requestsTo(fetchImpl, "PATCH", "/records/r-1")).toHaveLength(1));
    expect(bodyOf(fetchImpl, "PATCH", "/records/r-1")).toEqual({ title: "新標題", estimated_hours: null });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/apps/it_request/request_detail/r-1"));
  });

  it("沒有任何改動：不送請求，直接回 detail 頁", async () => {
    const fetchImpl = renderForm({ [GET_ONE]: () => ok(makeRecord()) }, { recordId: "r-1" });
    await screen.findByLabelText(/需求標題/);
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(requestsTo(fetchImpl, "PATCH", "/records/r-1")).toHaveLength(0);
    expect(router.push).toHaveBeenCalledWith("/apps/it_request/request_detail/r-1");
  });

  it("記錄 actions 沒有 update：顯示沒有權限", async () => {
    renderForm({ [GET_ONE]: () => ok(makeRecord({ actions: [] })) }, { recordId: "r-1" });
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有編輯這筆資料的權限");
  });

  it("404：找不到這筆資料", async () => {
    renderForm({ [GET_ONE]: () => jsonResponse(apiFail("NOT_FOUND", "找不到這筆資料"), 404) }, { recordId: "r-1" });
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這筆資料");
  });

  it("409 等錯誤用 FailureNotice 顯示", async () => {
    renderForm(
      {
        [GET_ONE]: () => ok(makeRecord()),
        [PATCH]: () => jsonResponse(apiFail("RECORD_NOT_EDITABLE", "目前狀態不可修改"), 409),
      },
      { recordId: "r-1" },
    );
    await userEvent.type(await screen.findByLabelText(/需求標題/), "x");
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("目前狀態不可修改");
  });
});
