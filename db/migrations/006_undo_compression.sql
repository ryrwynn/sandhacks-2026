-- db/migrations/006_undo_compression.sql
-- Reverses 005: drops the columnstore policy on price_observations, decompresses every compressed chunk one at a
-- time (a COMMIT per chunk keeps memory and locks small), then turns the columnstore off for the table.
-- Re-runnable: does nothing once no chunk is compressed and no policy exists.

CALL remove_columnstore_policy('price_observations', if_exists => true);

DO $$
DECLARE c regclass;
BEGIN
  FOR c IN
    SELECT format('%I.%I', chunk_schema, chunk_name)::regclass
    FROM timescaledb_information.chunks
    WHERE hypertable_name = 'price_observations' AND is_compressed
    ORDER BY range_start
  LOOP
    PERFORM decompress_chunk(c, true);
    COMMIT;
  END LOOP;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM timescaledb_information.chunks
                 WHERE hypertable_name = 'price_observations' AND is_compressed) THEN
    EXECUTE 'ALTER TABLE price_observations SET (timescaledb.enable_columnstore = false)';
  END IF;
END $$;
