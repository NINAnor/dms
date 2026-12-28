import maplibregl from 'maplibre-gl';
import { VectorControl } from 'maplibre-gl-vector';
import { isVectorLayerSelectionCancelled } from 'maplibre-gl-vector/errors';
import { useEffect, useRef, useState } from 'react';

import 'maplibre-gl/dist/maplibre-gl.css';
import 'maplibre-gl-vector/style.css';

import type { PreviewResource } from './types';

// Keep maplibre-gl-vector's dynamic protocol registration on this map's instance.
const maplibreGlobal = globalThis as typeof globalThis & {
  maplibregl?: typeof maplibregl;
};
maplibreGlobal.maplibregl = maplibregl;

export default function VectorPreview({ resource }: { resource: PreviewResource }) {
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const container = mapContainerRef.current;
    if (!container) return;

    let cancelled = false;
    setLoading(true);
    setError(null);

    let map: maplibregl.Map;
    try {
      map = new maplibregl.Map({
        container,
        style: 'https://tiles.openfreemap.org/styles/bright',
        center: [10, 72],
        zoom: 2,
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
      setLoading(false);
      return;
    }
    map.addControl(new maplibregl.NavigationControl(), 'top-right');
    map.addControl(new maplibregl.ScaleControl({ maxWidth: 80, unit: 'metric' }));

    map.once('load', () => {
      if (cancelled) return;

      try {
        const control = new VectorControl({
          collapsed: false,
          title: 'Vector data',
        });
        control.on('error', event => {
          if (!cancelled && event.error) {
            setError(event.error.message);
            setLoading(false);
          }
        });
        map.addControl(control, 'top-right');

        void control
          .addData(resource.uri, { name: resource.title })
          .then(() => {
            if (!cancelled) setLoading(false);
          })
          .catch(caught => {
            if (cancelled) return;
            setLoading(false);
            if (isVectorLayerSelectionCancelled(caught)) return;
            setError(caught instanceof Error ? caught.message : String(caught));
          });
      } catch (caught) {
        if (!cancelled) {
          setError(caught instanceof Error ? caught.message : String(caught));
          setLoading(false);
        }
      }
    });

    map.on('error', event => {
      if (!cancelled && event.error) {
        setError(event.error.message);
        setLoading(false);
      }
    });

    const observer = new ResizeObserver(() => map.resize());
    observer.observe(container);

    return () => {
      cancelled = true;
      observer.disconnect();
      map.remove();
    };
  }, [resource.id, resource.title, resource.uri]);

  return (
    <div className="vector-preview" aria-label={`Vector preview of ${resource.title}`}>
      {loading && <p role="status">Loading vector preview…</p>}
      {error && (
        <div className="preview-error" role="alert">
          <p>{error}</p>
          <p>
            Remote vector files must allow cross-origin requests. DuckDB-WASM formats also require
            jsDelivr to be reachable.
          </p>
        </div>
      )}
      <div ref={mapContainerRef} className="geo-preview-map" />
    </div>
  );
}
