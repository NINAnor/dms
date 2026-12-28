import maplibregl from 'maplibre-gl';
import { RasterControl } from 'maplibre-gl-raster';
import { useEffect, useRef, useState } from 'react';

import 'maplibre-gl/dist/maplibre-gl.css';
import 'maplibre-gl-raster/style.css';

import type { PreviewResource } from './types';

export default function RasterPreview({ resource }: { resource: PreviewResource }) {
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const container = mapContainerRef.current;
    if (!container) return;

    let cancelled = false;
    let control: RasterControl | undefined;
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
        control = new RasterControl({
          collapsed: false,
          className: 'catalog-raster-preview-control',
          engine: 'maplibre-gl-raster',
          title: 'Raster',
        });
        control.on('error', event => {
          if (!cancelled && event.error) {
            setError(event.error.message);
            setLoading(false);
          }
        });
        map.addControl(control, 'top-right');

        void control
          .addRaster(resource.uri, { name: resource.title })
          .then(() => {
            if (!cancelled) setLoading(false);
          })
          .catch(caught => {
            if (!cancelled) {
              setError(caught instanceof Error ? caught.message : String(caught));
              setLoading(false);
            }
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
    <div className="raster-preview" aria-label={`Raster preview of ${resource.title}`}>
      {loading && <p role="status">Loading raster preview…</p>}
      {error && (
        <div className="preview-error" role="alert">
          <p>{error}</p>
          <p>
            Check that the COG allows cross-origin byte-range requests and the basemap is reachable.
          </p>
        </div>
      )}
      <div ref={mapContainerRef} className="raster-preview-map" />
    </div>
  );
}
