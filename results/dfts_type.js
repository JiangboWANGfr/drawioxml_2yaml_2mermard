var xml = `<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/><mxCell id="2" value="" style="verticalLabelPosition=middle;verticalAlign=middle;html=1;shape=trapezoid;perimeter=trapezoidPerimeter;whiteSpace=wrap;size=0.23;arcSize=10;flipV=1;labelPosition=center;align=center;rotation=-90;" vertex="1" parent="1"><mxGeometry x="237" y="324" width="100" height="60" as="geometry"/></mxCell></root></mxGraphModel>`;
try {
  xml = mxUtils.getXml(mxUtils.parseXml(xml));  // 解析 + 序列化
} catch (e) {
  console.warn('XML 解析失败，但仍尝试压缩原文：', e);
}
var data = Graph.compress(xml);
console.log(data);



var xml = `<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/><object label="&lt;span style=&quot;text-wrap-mode: nowrap;&quot;&gt;SCANHOST&lt;/span&gt;" dfts_type="scanhost" id="2"><mxCell style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="1"><mxGeometry x="340" y="320" width="120" height="60" as="geometry"/></mxCell></object></root></mxGraphModel>`;
try {
  xml = mxUtils.getXml(mxUtils.parseXml(xml));  // 解析 + 序列化
} catch (e) {
  console.warn('XML 解析失败，但仍尝试压缩原文：', e);
}
var data = Graph.compress(xml);
console.log(data);