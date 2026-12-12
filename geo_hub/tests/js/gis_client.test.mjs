import test from 'node:test';
import assert from 'node:assert/strict';
import { catalogTileTemplate, changeTileTemplate, explorerPin, parseCoordinates, atlasLink } from '../../web/gis/client.mjs';

test('all GIS clients encode IDs and preserve the XYZ placeholders',()=>{
  assert.equal(catalogTileTemplate('scene:1/a'),'/api/catalog/products/scene%3A1%2Fa/tiles/{z}/{x}/{y}.png');
  assert.equal(changeTileTemplate('field ?','current','ref/2'),'/api/portal/fields/field%20%3F/change/current/ref%2F2/{z}/{x}/{y}.png');
  assert.equal(atlasLink('field & ?'),'/workspace/atlas/?field=field%20%26%20%3F');
});
test('the public pin handoff carries only coordinates and rejects malformed positions',()=>{
  const link=explorerPin({lat:12.5,lon:-99.125,field:'private'});
  assert.equal(link,'/#point=12.500000%2C-99.125000');
  assert.deepEqual(parseCoordinates(new URLSearchParams(link.slice(2)).get('point')),{lat:12.5,lon:-99.125});
  assert.throws(()=>explorerPin({lat:91,lon:0}));
});
