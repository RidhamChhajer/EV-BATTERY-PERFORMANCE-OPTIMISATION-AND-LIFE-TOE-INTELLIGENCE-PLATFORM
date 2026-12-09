import type { Subsystem } from './powertrain'

/** Where each part sits on a 12 m bus (bus-local metres), for cameras and labels. Pure data, so the page can use it without loading the 3D code. */
export const ANCHORS: Record<Subsystem, [number, number, number]> = {
  motor: [2.2, 0.62, 0], inverter: [2.2, 1.12, 0], regen: [2.2, 0.9, 0.95], brakes: [2.2, 0.52, 1.0],
  pack: [-1.5, 0.75, 0], cooling: [6.0, 1.9, 0], charger: [-4.55, 1.05, 1.33], controller: [0, 4.5, 0],
}
export type LabCam = { pos: [number, number, number]; target: [number, number, number]; nonce: number }
export const OVERVIEW: Omit<LabCam, 'nonce'> = { pos: [3, 18, 22], target: [0, 0.6, 0.4] }
/** A camera that looks at one part of a bus: from the front-right, a little above. */
export function focusCam(sub: Subsystem, offsetZ: number): Omit<LabCam, 'nonce'> {
  const [x, y, z] = ANCHORS[sub]
  return { pos: [x - 3, y + 3.4 + (sub === 'controller' ? 1 : 0), z + offsetZ + 7], target: [x, y, z + offsetZ] }
}
