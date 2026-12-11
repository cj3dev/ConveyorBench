// CHAOS mode entry: its own page (chaos.html) and its own bundle, separate from the replay viewer.
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { ChaosApp } from './ChaosApp';
import './chaos.css';

const root = document.getElementById('chaos-root');
if (root)
  createRoot(root).render(
    <StrictMode>
      <ChaosApp />
    </StrictMode>,
  );
