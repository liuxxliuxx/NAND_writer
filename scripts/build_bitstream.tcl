set origin_dir [file normalize [file join [file dirname [info script]] ..]]
cd $origin_dir

read_verilog [file join $origin_dir NAND_writer.srcs sources_1 new payload_rom.v]
read_verilog [file join $origin_dir NAND_writer.srcs sources_1 new nand_writer_core.v]
read_verilog [file join $origin_dir NAND_writer.srcs sources_1 new nand_writer_top.v]

synth_design -top nand_writer_top -part xc7a200tfbg676-1
read_xdc [file join $origin_dir NAND_writer.srcs constrs_1 new nand_writer.xdc]

opt_design
place_design
phys_opt_design
route_design

file mkdir [file join $origin_dir reports]
file mkdir [file join $origin_dir bitstream]
report_utilization -file [file join $origin_dir reports nand_writer_utilization_routed.rpt]
report_timing_summary -file [file join $origin_dir reports nand_writer_timing_summary_routed.rpt]
report_drc -file [file join $origin_dir reports nand_writer_drc_routed.rpt]
write_bitstream -force [file join $origin_dir bitstream NAND_writer.bit]

puts "NAND_WRITER_BITSTREAM_PASS"
