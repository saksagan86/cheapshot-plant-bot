[out:json][timeout:300];
area["name"="Rotterdam"]["boundary"="administrative"]["admin_level"="8"]->.a;
way(area.a)["highway"]["highway"!~"^(motorway|motorway_link|trunk|trunk_link|construction|proposed|raceway|bus_guideway|escape|abandoned|platform)$"]["access"!~"^(private|no)$"]["foot"!="no"];
out body qt;
>;
out skel qt;
