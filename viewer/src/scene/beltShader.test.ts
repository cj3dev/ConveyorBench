import { describe, expect, it } from 'vitest';
import { BELT_FRAGMENT, CHEVRON_STRENGTH } from './beltShader';

// The belt shader is GLSL and cannot run here; this pins the contract a still frame depends on: the forward chevrons
// are bright only on a belt that is RUNNING (status 0) and dim on a stopped, faulted or locked-out belt.
describe('belt chevrons follow the belt status', () => {
  it('scales the chevron brightness by a "moving" factor derived from the status attribute', () => {
    expect(BELT_FRAGMENT).toMatch(/float moving=step\(vStatus,\.5\);/);
    expect(BELT_FRAGMENT).toMatch(/arrow\*\(moving\*[\d.]+\+\(1\.-moving\)\*[\d.]+\)/);
  });
  it('keeps the dim chevron well below the bright one, and not invisible', () => {
    expect(CHEVRON_STRENGTH.running).toBeGreaterThanOrEqual(0.8);
    expect(CHEVRON_STRENGTH.stopped).toBeLessThanOrEqual(0.25);
    expect(CHEVRON_STRENGTH.stopped).toBeGreaterThan(0);
    expect(BELT_FRAGMENT).toContain(`moving*${CHEVRON_STRENGTH.running}+(1.-moving)*${CHEVRON_STRENGTH.stopped}`);
  });
});
