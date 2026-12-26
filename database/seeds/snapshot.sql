-- seed 冪等驗證用：輸出 seed 管理的資料（不含 created_at／updated_at）。
-- CI 執行兩次 seed，各自輸出一次，兩份結果必須完全相同。
SELECT 'organizations' AS t, id::text, code, name, status FROM organizations ORDER BY code;
SELECT 'departments' AS t, id::text, organization_id::text, parent_id::text, code, name FROM departments ORDER BY code;
SELECT 'roles' AS t, id::text, code, name FROM roles ORDER BY code;
SELECT 'permissions' AS t, id::text, code, description FROM permissions ORDER BY code;
SELECT 'role_permissions' AS t, rp.id::text, r.code, p.code
  FROM role_permissions rp JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id
  ORDER BY r.code, p.code;
SELECT 'users' AS t, count(*) FROM users;
SELECT 'user_roles' AS t, ur.id::text, u.email, r.code
  FROM user_roles ur JOIN users u ON u.id = ur.user_id JOIN roles r ON r.id = ur.role_id
  ORDER BY u.email, r.code;
SELECT 'agents' AS t, id::text, code, name, agent_type, model_provider, model_name, token_budget,
       timeout_seconds, max_retries, status, implemented
  FROM agents ORDER BY code;
SELECT 'alert_rules' AS t, id::text, code, enabled, thresholds::text, severity, silence_windows::text, description
  FROM alert_rules ORDER BY code;
