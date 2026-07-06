`timescale 1ns/1ps

module nand_writer_top #(
    parameter PAGE_BYTES = 2048,
    parameter PAYLOAD_PAGES = 64,
    parameter POWERUP_WAIT_CYCLES = 1024,
    parameter MIN_READY_WAIT_CYCLES = 8,
    parameter RESET_TIMEOUT_CYCLES = 25000000,
    parameter ERASE_TIMEOUT_CYCLES = 25000000,
    parameter PROGRAM_TIMEOUT_CYCLES = 25000000
)(
    input  wire       FPGA_CLK_IN,
    input  wire       FPGA_RSTn_IN,
    inout  wire [7:0] FPGA_NAND_D,
    output wire       FPGA_NAND_CLE,
    output wire       FPGA_NAND_ALE,
    input  wire       FPGA_NAND_RDY,
    output wire       FPGA_NAND_RD_N,
    output wire       FPGA_NAND_CE_N,
    output wire       FPGA_NAND_WR_N,
    output wire       FPGA_NAND_WP_N,
    output wire [7:0] FPGA_LED
);
    reg [2:0] rst_sync;
    wire rst;
    wire [7:0] led_value;
    wire done;
    wire error;
    wire [7:0] last_status;

    always @(posedge FPGA_CLK_IN or negedge FPGA_RSTn_IN) begin
        if (!FPGA_RSTn_IN) begin
            rst_sync <= 3'b111;
        end else begin
            rst_sync <= {rst_sync[1:0], 1'b0};
        end
    end

    assign rst = rst_sync[2];
    assign FPGA_LED = ~led_value;

    nand_writer_core #(
        .PAGE_BYTES(PAGE_BYTES),
        .PAYLOAD_PAGES(PAYLOAD_PAGES),
        .POWERUP_WAIT_CYCLES(POWERUP_WAIT_CYCLES),
        .MIN_READY_WAIT_CYCLES(MIN_READY_WAIT_CYCLES),
        .RESET_TIMEOUT_CYCLES(RESET_TIMEOUT_CYCLES),
        .ERASE_TIMEOUT_CYCLES(ERASE_TIMEOUT_CYCLES),
        .PROGRAM_TIMEOUT_CYCLES(PROGRAM_TIMEOUT_CYCLES)
    ) u_core(
        .clk(FPGA_CLK_IN),
        .rst(rst),
        .nand_d(FPGA_NAND_D),
        .nand_cle(FPGA_NAND_CLE),
        .nand_ale(FPGA_NAND_ALE),
        .nand_ce_n(FPGA_NAND_CE_N),
        .nand_re_n(FPGA_NAND_RD_N),
        .nand_we_n(FPGA_NAND_WR_N),
        .nand_wp_n(FPGA_NAND_WP_N),
        .nand_rdy(FPGA_NAND_RDY),
        .done(done),
        .error(error),
        .led_value(led_value),
        .last_status(last_status)
    );
endmodule
