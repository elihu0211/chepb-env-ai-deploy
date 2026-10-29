-- RAGFlow 啟動前的資料庫前置條件，由 ragflow-web／worker／datasync 的 initContainer
-- `ensure-db-preconditions` 在每次 pod 啟動時執行（三者啟動時都會跑 migrate_db）。
--
-- tenant_model_instance.extra、tenant_model.extra 是 NOT NULL，Postgres 上卻沒有預設值；
-- v0.27.x 的 model provider migration 插入時不帶 extra，在 Postgres 上中止，之後所有檢索
-- 回 `character varying & integer` 錯誤（2026-10-28 staging 換 v0.27.3 實測，當時手動 ALTER 修好）。
-- 對 v0.26.4 無害：只補預設值，不改既有資料。
--
-- 冪等：
-- - 資料表不存在（全新資料庫、DR 重建的第一次啟動）就略過，由 RAGFlow 自己建表；
--   沒有這層守衛，initContainer 會永遠失敗、RAGFlow 起不來。
-- - 已有預設值就不動，所以平常啟動不會執行 ALTER、不取表鎖。
-- lock_timeout：真的要補時若被長交易擋住，寧可 initContainer 失敗重試，也不要卡住啟動。
-- 測試：backend/tests/db/test_ragflow_db_preconditions.py。
SET lock_timeout = '5s';

DO $$
DECLARE
  t text;
  rel regclass;
BEGIN
  FOREACH t IN ARRAY ARRAY['tenant_model_instance', 'tenant_model'] LOOP
    rel := to_regclass('public.' || t);
    IF rel IS NULL THEN
      RAISE NOTICE '%: 資料表不存在，略過', t;
    ELSIF EXISTS (
      SELECT 1 FROM pg_attribute
      WHERE attrelid = rel AND attname = 'extra' AND NOT attisdropped AND NOT atthasdef
    ) THEN
      EXECUTE format('ALTER TABLE %s ALTER COLUMN extra SET DEFAULT %L', rel, '{}');
      RAISE NOTICE '%.extra: 已補上預設值', t;
    ELSE
      RAISE NOTICE '%.extra: 已有預設值或沒有此欄，不動', t;
    END IF;
  END LOOP;
END $$;
