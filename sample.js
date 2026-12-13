// Fictional, editable example. Coordinates are in the same projected space
// as imports. Hand-placed bends and text give the sample a print layout.
function exampleNetwork() {
  const stations = [], lines = [];
  // Place the upright names clear of tracks and end badges in portrait view.
  const portraitLabels = {
    1:'r',2:'l',3:'br',4:'r',5:'r',6:'l',7:'tl',8:'r',9:'r',
    10:'b',11:'t',12:'r',13:'r',14:'b',15:'tl',16:'r',17:'r',
    18:'r',19:'tr',20:'l',21:'bl',22:'tr',23:'r',24:'r',25:'l',
    26:'r',27:'r',28:'l',29:'r',30:'tr',31:'b',32:'t',33:'br',34:'l'
  };
  function line(name, points) {
    const stops = [], shape = [];
    for (const p of points) {
      if (typeof p === 'number') {
        stops.push(p);
        shape.push(p);
      } else if (p.length === 2) shape.push(p);
      else {
        const [id, name, x, y, label, dx=0, dy=0] = p;
        stations.push({id, name, x:x+dx, y:y+dy, diagram:[x,y], label, portraitLabel:portraitLabels[id]});
        stops.push(id);
        shape.push(id);
      }
    }
    lines.push({name, stops, shape, mode:'train', group:[]});
  }
  line('Crosstown Line', [
    [1,'West End',86,310,'t',-6,14], [2,'Ashfield',188,310,'b',8,-10],
    [3,'Museum',298,310,'tr'], [320,310], [380,370],
    [4,'City Hall',404,370,'t',-8,-5], [5,'Central',500,370,'r'],
    [6,'Eastgate',600,370,'t',-4,24], [7,'Richmond',690,370,'r'],
    [706,370],[792,284],[8,'Belmont',818,284,'t',3,11], [9,'Bayside',944,284,'b',8,-9]
  ]);
  line('Northern Line', [
    [10,'Northwood',310,82,'r',-8,11], [11,'Kingsley',310,157,'l',18,0],
    [310,180],[12,'Rose Park',360,230,'r',13,-10], [13,'Library',430,300,'r',-14,-8],
    5,[14,'Southbank',500,454,'r',-9,-12],[500,482],
    [15,'Victoria',568,550,'bl'],[659,641],[16,'Fairview',684,641,'b',9,19],
    [17,'Oaklands',810,641,'b',1,-8]
  ]);
  line('Parkside Line', [
    [18,'Hillcrest',150,614,'l',-11,-10],[19,'Glen Park',226,538,'l',-10,-26],
    [320,444],[20,'Market',333,444,'b',6,16],[21,'Junction',416,444,'br'],
    [426,444],5,[22,'Gardens',566,304,'r',-13,-16],[618,252],
    [23,'University',690,252,'br'],[710,252],[24,'Highfield',782,180,'r',7,14],
    [25,'Pine Ridge',870,92,'r',-10,-3]
  ]);
  line('Harbour Line', [
    [26,'Harbour',82,188,'t',-7,13], [27,'Old Port',176,188,'t',16,6],
    3,[416,428],21,[416,550],[28,'Stadium',458,550,'b',14,-16],
    15,[29,'Lakeside',690,550,'t',-9,14],[816,550],[30,'Wharf',920,446,'tl'],
    [948,418],[31,'Marina',948,372,'r',8,-12]
  ]);
  line('Eastern Line', [
    [32,'Airport',590,82,'l',33,-6], [33,'Terminal 2',590,152,'l',-28,-14],
    23,7,[690,398],[738,446],[34,'Riverside',787,446,'b',0,27],30
  ]);
  return {name:'Westbridge', sample:true, stations, lines};
}
