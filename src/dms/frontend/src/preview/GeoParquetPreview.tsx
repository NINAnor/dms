import { readGeoParquet } from '@geoarrow/geoparquet-wasm';
import { tableFromIPC, type Table } from 'apache-arrow';
import { Tab, TabGroup, TabList, TabPanel, TabPanels } from '@headlessui/react';
import wasmInit, { readParquet } from 'parquet-wasm';
import { useCallback, useEffect, useMemo, useState } from 'react';

import 'maplibre-gl/dist/maplibre-gl.css';

import PreviewTable, { type PreviewTablePage } from './PreviewTable';
import VectorPreview from './VectorPreview';
import type { GdalLayer, PreviewResource } from './types';

const CORS_HINT =
  'Remote files must allow cross-origin requests (CORS) from this site. Check the dataset storage’s CORS configuration if the file could not be fetched.';

async function loadGeoParquet(uri: string, signal: AbortSignal): Promise<Table> {
  const response = await fetch(uri, { signal });
  if (!response.ok) {
    throw new Error(`Could not load GeoParquet (${response.status} ${response.statusText}).`);
  }

  const bytes = new Uint8Array(await response.arrayBuffer());
  try {
    const wasmTable = readGeoParquet(bytes);
    return tableFromIPC(wasmTable.intoIPCStream());
  } catch (wkbError) {
    try {
      await wasmInit();
      const wasmTable = readParquet(bytes);
      return tableFromIPC(wasmTable.intoIPCStream());
    } catch {
      throw wkbError;
    }
  }
}

function getGeometryTypes(layers: GdalLayer[] | undefined): Map<string, string> {
  return new Map(
    layers?.flatMap(
      layer =>
        layer.geometryFields?.flatMap(field =>
          field.name ? [[field.name, field.type ?? 'Geometry']] : [],
        ) ?? [],
    ) ?? [],
  );
}

function loadArrowPreviewPage(
  table: Table,
  geometryTypes: Map<string, string>,
  offset: number,
  limit: number,
): PreviewTablePage {
  const columns = table.schema.fields.map(field => field.name);
  const geometryColumns = columns.filter(column => geometryTypes.has(column));
  const columnVectors = columns.map(column => table.getChild(column));
  const end = Math.min(offset + limit, table.numRows);
  const rows = Array.from({ length: Math.max(0, end - offset) }, (_, rowOffset) => {
    const rowIndex = offset + rowOffset;
    return Object.fromEntries(
      columns.map((column, columnIndex) => {
        const value = columnVectors[columnIndex]?.get(rowIndex);
        return [
          column,
          value === null || value === undefined ? value : (geometryTypes.get(column) ?? value),
        ];
      }),
    );
  });

  return { columns, geometryColumns, rows, hasMore: end < table.numRows };
}

function GeoParquetTablePreview({ resource }: { resource: PreviewResource }) {
  const [table, setTable] = useState<Table | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setTable(null);
    setError(null);
    setLoading(true);

    void loadGeoParquet(resource.uri, controller.signal)
      .then(setTable)
      .catch(caught => {
        if (controller.signal.aborted) return;
        setError(caught instanceof Error ? caught.message : String(caught));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [resource.uri]);

  const geometryTypes = useMemo(
    () => getGeometryTypes(resource.metadata.layers),
    [resource.metadata.layers],
  );
  const loadTablePage = useCallback(
    async (offset: number, limit: number) => {
      if (!table) throw new Error('GeoParquet table is not ready.');
      return loadArrowPreviewPage(table, geometryTypes, offset, limit);
    },
    [geometryTypes, table],
  );

  if (loading) return <p role="status">Loading GeoParquet table…</p>;
  if (error) {
    return (
      <div className="preview-error" role="alert">
        <p>{error}</p>
        <p>{CORS_HINT}</p>
      </div>
    );
  }
  if (table?.numRows === 0) return <p>No features found.</p>;
  if (!table) return null;

  return (
    <PreviewTable
      resetKey={`${resource.id}-${resource.uri}-${table.numRows}`}
      loadPage={loadTablePage}
      onError={caught => setError(caught instanceof Error ? caught.message : String(caught))}
    />
  );
}

export default function GeoParquetPreview({ resource }: { resource: PreviewResource }) {
  const [selectedTab, setSelectedTab] = useState(0);

  return (
    <div
      className="preview"
      data-resource-id={resource.id}
      role="region"
      aria-label={`Preview of ${resource.title}`}
    >
      <TabGroup selectedIndex={selectedTab} onChange={setSelectedTab}>
        <TabList className="tabs tabs-bordered" aria-label="Preview mode">
          <Tab className={({ selected }) => `tab ${selected ? 'tab-active' : ''}`}>Map</Tab>
          <Tab className={({ selected }) => `tab ${selected ? 'tab-active' : ''}`}>Table</Tab>
        </TabList>
        <TabPanels>
          <TabPanel>
            <VectorPreview resource={resource} />
          </TabPanel>
          <TabPanel unmount={false}>
            {selectedTab === 1 && <GeoParquetTablePreview resource={resource} />}
          </TabPanel>
        </TabPanels>
      </TabGroup>
    </div>
  );
}
