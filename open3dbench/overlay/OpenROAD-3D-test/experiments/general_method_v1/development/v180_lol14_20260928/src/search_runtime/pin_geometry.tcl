# Fresh B geometry only. No STA, mutation, routing or source imports.
proc hx {s} {return [binary encode hex [encoding convertto utf-8 $s]]}
read_db /input/B.odb
set db [ord::get_db]
set block [ord::get_db_block]
set out [open /output/pin_geometry.tsv w]
puts $out "DBU\t[$block getDbUnitsPerMicron]"
foreach lib [$db getLibs] {
    foreach master [$lib getMasters] {
        set mh [hx [$master getName]]
        lassign [$master getOrigin] ox oy
        puts $out [join [list MASTER $mh [$master getWidth] [$master getHeight] $ox $oy] "\t"]
        foreach term [$master getMTerms] {
            if {[$term getSigType] in {POWER GROUND}} {continue}
            set ph [hx [$term getName]]
            foreach mpin [$term getMPins] {
                foreach box [$mpin getGeometry] {
                    puts $out [join [list SHAPE $mh $ph [$term getIoType] [$box xMin] [$box yMin] [$box xMax] [$box yMax]] "\t"]
                }
            }
        }
    }
}
foreach net [$block getNets] {
    if {[$net getSigType] in {POWER GROUND}} {continue}
    set nh [hx [$net getName]]
    foreach pin [$net getITerms] {
        lassign [$pin getAvgXY] valid x y
        puts $out [join [list PIN $nh [hx [[$pin getInst] getName]] [hx [[$pin getMTerm] getName]] $valid $x $y] "\t"]
    }
    foreach term [$net getBTerms] {
        foreach bpin [$term getBPins] {
            foreach box [$bpin getBoxes] {
                if {[$box getTechLayer] eq "NULL"} {continue}
                puts $out [join [list PORT $nh [hx [$term getName]] [$box xMin] [$box yMin] [$box xMax] [$box yMax]] "\t"]
            }
        }
    }
}
close $out
