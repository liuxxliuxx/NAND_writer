`timescale 1ns/1ps

module nand_writer_core #(
    parameter PAGE_BYTES = 2048,
    parameter PAYLOAD_PAGES = 64,
    parameter POWERUP_WAIT_CYCLES = 1024,
    parameter MIN_READY_WAIT_CYCLES = 8,
    parameter RESET_TIMEOUT_CYCLES = 25000000,
    parameter ERASE_TIMEOUT_CYCLES = 25000000,
    parameter PROGRAM_TIMEOUT_CYCLES = 25000000
)(
    input  wire       clk,
    input  wire       rst,
    inout  wire [7:0] nand_d,
    output reg        nand_cle,
    output reg        nand_ale,
    output reg        nand_ce_n,
    output reg        nand_re_n,
    output reg        nand_we_n,
    output reg        nand_wp_n,
    input  wire       nand_rdy,
    output reg        done,
    output reg        error,
    output reg [7:0]  led_value,
    output reg [7:0]  last_status
);
    localparam LED_IDLE    = 8'h00;
    localparam LED_RESET   = 8'h01;
    localparam LED_ERASE   = 8'h02;
    localparam LED_PROGRAM = 8'h04;
    localparam LED_DONE    = 8'h3c;
    localparam LED_ERROR   = 8'hc3;
    localparam [15:0] MAX_PAYLOAD_PAGES = PAYLOAD_PAGES;

    localparam S_POWERUP           = 8'd0;
    localparam S_RESET_CMD         = 8'd1;
    localparam S_RESET_WAIT        = 8'd2;
    localparam S_ERASE_CMD60       = 8'd3;
    localparam S_ERASE_ADDR_NEXT   = 8'd4;
    localparam S_ERASE_ADDR_ADV    = 8'd5;
    localparam S_ERASE_CMDD0       = 8'd6;
    localparam S_ERASE_WAIT        = 8'd7;
    localparam S_ERASE_STATUS_CMD  = 8'd8;
    localparam S_ERASE_STATUS_READ = 8'd9;
    localparam S_ERASE_STATUS_CHK  = 8'd10;
    localparam S_PROG_CMD80        = 8'd11;
    localparam S_PROG_ADDR_NEXT    = 8'd12;
    localparam S_PROG_ADDR_ADV     = 8'd13;
    localparam S_PROG_DATA_NEXT    = 8'd14;
    localparam S_PROG_DATA_ADV     = 8'd15;
    localparam S_PROG_CMD10        = 8'd16;
    localparam S_PROG_WAIT         = 8'd17;
    localparam S_PROG_STATUS_CMD   = 8'd18;
    localparam S_PROG_STATUS_READ  = 8'd19;
    localparam S_PROG_STATUS_CHK   = 8'd20;
    localparam S_DONE              = 8'd21;
    localparam S_ERROR             = 8'd22;
    localparam S_WAIT_RDY          = 8'd23;
    localparam S_WR_SETUP          = 8'd24;
    localparam S_WR_LOW            = 8'd25;
    localparam S_WR_LOW_HOLD       = 8'd26;
    localparam S_WR_HIGH           = 8'd27;
    localparam S_WR_RECOVER        = 8'd28;
    localparam S_RD_SETUP          = 8'd29;
    localparam S_RD_LOW            = 8'd30;
    localparam S_RD_WAIT1          = 8'd31;
    localparam S_RD_WAIT2          = 8'd32;
    localparam S_RD_SAMPLE         = 8'd33;

    reg [7:0]  state;
    reg [7:0]  wr_return;
    reg [7:0]  wait_return;
    reg [7:0]  rd_return;
    reg [7:0]  wr_data;
    reg        wr_cle;
    reg        wr_ale;
    reg [7:0]  dq_out;
    reg        dq_oe;
    reg [2:0]  addr_index;
    reg [10:0] byte_count;
    reg [15:0] page_index;
    reg [31:0] wait_count;
    reg [31:0] timeout_ctr;
    reg [31:0] timeout_limit;
    reg [7:0]  status_sample;
    wire [16:0] payload_addr;
    wire [7:0] payload_byte;
    wire [6:0] payload_used_pages;
    wire [15:0] target_pages;

    payload_rom u_payload_rom(
        .addr(payload_addr),
        .data(payload_byte),
        .used_pages(payload_used_pages)
    );

    assign nand_d = dq_oe ? dq_out : 8'hzz;
    assign payload_addr = {page_index[5:0], byte_count};
    assign target_pages = ({9'd0, payload_used_pages} < MAX_PAYLOAD_PAGES) ? {9'd0, payload_used_pages} : MAX_PAYLOAD_PAGES;

    function [7:0] program_addr_byte;
        input [2:0] index;
        input [15:0] page;
        begin
            case (index)
                3'd0: program_addr_byte = 8'h00;
                3'd1: program_addr_byte = 8'h00;
                3'd2: program_addr_byte = page[7:0];
                3'd3: program_addr_byte = page[15:8];
                default: program_addr_byte = 8'h00;
            endcase
        end
    endfunction

    task queue_write_byte;
        input [7:0] data;
        input       cle;
        input       ale;
        input [7:0] next_state;
        begin
            wr_data <= data;
            wr_cle <= cle;
            wr_ale <= ale;
            wr_return <= next_state;
            state <= S_WR_SETUP;
        end
    endtask

    task queue_ready_wait;
        input [31:0] limit;
        input [7:0]  next_state;
        begin
            timeout_ctr <= 32'd0;
            wait_count <= 32'd0;
            timeout_limit <= limit;
            wait_return <= next_state;
            state <= S_WAIT_RDY;
        end
    endtask

    task queue_status_read;
        input [7:0] next_state;
        begin
            rd_return <= next_state;
            state <= S_RD_SETUP;
        end
    endtask

    always @(posedge clk) begin
        if (rst) begin
            state <= S_POWERUP;
            wr_return <= S_POWERUP;
            wait_return <= S_POWERUP;
            rd_return <= S_POWERUP;
            wr_data <= 8'h00;
            wr_cle <= 1'b0;
            wr_ale <= 1'b0;
            dq_out <= 8'h00;
            dq_oe <= 1'b0;
            addr_index <= 3'd0;
            byte_count <= 11'd0;
            page_index <= 16'd0;
            wait_count <= 32'd0;
            timeout_ctr <= 32'd0;
            timeout_limit <= 32'd0;
            status_sample <= 8'h00;
            last_status <= 8'h00;
            done <= 1'b0;
            error <= 1'b0;
            led_value <= LED_IDLE;
            nand_cle <= 1'b0;
            nand_ale <= 1'b0;
            nand_ce_n <= 1'b1;
            nand_re_n <= 1'b1;
            nand_we_n <= 1'b1;
            nand_wp_n <= 1'b1;
        end else begin
            case (state)
                S_POWERUP: begin
                    done <= 1'b0;
                    error <= 1'b0;
                    led_value <= LED_RESET;
                    nand_ce_n <= 1'b1;
                    nand_re_n <= 1'b1;
                    nand_we_n <= 1'b1;
                    nand_wp_n <= 1'b1;
                    dq_oe <= 1'b0;
                    if (wait_count >= POWERUP_WAIT_CYCLES) begin
                        wait_count <= 32'd0;
                        state <= S_RESET_CMD;
                    end else begin
                        wait_count <= wait_count + 32'd1;
                    end
                end

                S_RESET_CMD: begin
                    nand_ce_n <= 1'b0;
                    nand_wp_n <= 1'b1;
                    queue_write_byte(8'hff, 1'b1, 1'b0, S_RESET_WAIT);
                end

                S_RESET_WAIT: begin
                    queue_ready_wait(RESET_TIMEOUT_CYCLES, S_ERASE_CMD60);
                end

                S_ERASE_CMD60: begin
                    led_value <= LED_ERASE;
                    addr_index <= 3'd0;
                    page_index <= 16'd0;
                    queue_write_byte(8'h60, 1'b1, 1'b0, S_ERASE_ADDR_NEXT);
                end

                S_ERASE_ADDR_NEXT: begin
                    queue_write_byte(8'h00, 1'b0, 1'b1, S_ERASE_ADDR_ADV);
                end

                S_ERASE_ADDR_ADV: begin
                    if (addr_index == 3'd2) begin
                        state <= S_ERASE_CMDD0;
                    end else begin
                        addr_index <= addr_index + 3'd1;
                        state <= S_ERASE_ADDR_NEXT;
                    end
                end

                S_ERASE_CMDD0: begin
                    queue_write_byte(8'hd0, 1'b1, 1'b0, S_ERASE_WAIT);
                end

                S_ERASE_WAIT: begin
                    queue_ready_wait(ERASE_TIMEOUT_CYCLES, S_ERASE_STATUS_CMD);
                end

                S_ERASE_STATUS_CMD: begin
                    queue_write_byte(8'h70, 1'b1, 1'b0, S_ERASE_STATUS_READ);
                end

                S_ERASE_STATUS_READ: begin
                    queue_status_read(S_ERASE_STATUS_CHK);
                end

                S_ERASE_STATUS_CHK: begin
                    last_status <= status_sample;
                    led_value <= status_sample;
                    if (status_sample[0]) begin
                        state <= S_ERROR;
                    end else begin
                        page_index <= 16'd0;
                        state <= S_PROG_CMD80;
                    end
                end

                S_PROG_CMD80: begin
                    led_value <= LED_PROGRAM;
                    addr_index <= 3'd0;
                    queue_write_byte(8'h80, 1'b1, 1'b0, S_PROG_ADDR_NEXT);
                end

                S_PROG_ADDR_NEXT: begin
                    queue_write_byte(program_addr_byte(addr_index, page_index), 1'b0, 1'b1, S_PROG_ADDR_ADV);
                end

                S_PROG_ADDR_ADV: begin
                    if (addr_index == 3'd4) begin
                        byte_count <= 11'd0;
                        state <= S_PROG_DATA_NEXT;
                    end else begin
                        addr_index <= addr_index + 3'd1;
                        state <= S_PROG_ADDR_NEXT;
                    end
                end

                S_PROG_DATA_NEXT: begin
                    queue_write_byte(payload_byte, 1'b0, 1'b0, S_PROG_DATA_ADV);
                end

                S_PROG_DATA_ADV: begin
                    if (byte_count == (PAGE_BYTES - 1)) begin
                        byte_count <= 11'd0;
                        state <= S_PROG_CMD10;
                    end else begin
                        byte_count <= byte_count + 11'd1;
                        state <= S_PROG_DATA_NEXT;
                    end
                end

                S_PROG_CMD10: begin
                    queue_write_byte(8'h10, 1'b1, 1'b0, S_PROG_WAIT);
                end

                S_PROG_WAIT: begin
                    queue_ready_wait(PROGRAM_TIMEOUT_CYCLES, S_PROG_STATUS_CMD);
                end

                S_PROG_STATUS_CMD: begin
                    queue_write_byte(8'h70, 1'b1, 1'b0, S_PROG_STATUS_READ);
                end

                S_PROG_STATUS_READ: begin
                    queue_status_read(S_PROG_STATUS_CHK);
                end

                S_PROG_STATUS_CHK: begin
                    last_status <= status_sample;
                    led_value <= status_sample;
                    if (status_sample[0]) begin
                        state <= S_ERROR;
                    end else if (page_index == (target_pages - 16'd1)) begin
                        state <= S_DONE;
                    end else begin
                        page_index <= page_index + 16'd1;
                        state <= S_PROG_CMD80;
                    end
                end

                S_DONE: begin
                    done <= 1'b1;
                    error <= 1'b0;
                    led_value <= LED_DONE;
                    nand_ce_n <= 1'b1;
                    nand_re_n <= 1'b1;
                    nand_we_n <= 1'b1;
                    nand_cle <= 1'b0;
                    nand_ale <= 1'b0;
                    dq_oe <= 1'b0;
                    state <= S_DONE;
                end

                S_ERROR: begin
                    done <= 1'b0;
                    error <= 1'b1;
                    led_value <= LED_ERROR;
                    nand_ce_n <= 1'b1;
                    nand_re_n <= 1'b1;
                    nand_we_n <= 1'b1;
                    nand_cle <= 1'b0;
                    nand_ale <= 1'b0;
                    dq_oe <= 1'b0;
                    state <= S_ERROR;
                end

                S_WAIT_RDY: begin
                    if (wait_count < MIN_READY_WAIT_CYCLES) begin
                        wait_count <= wait_count + 32'd1;
                    end else if (nand_rdy) begin
                        state <= wait_return;
                    end else if (timeout_ctr >= timeout_limit) begin
                        state <= S_ERROR;
                    end else begin
                        timeout_ctr <= timeout_ctr + 32'd1;
                    end
                end

                S_WR_SETUP: begin
                    nand_re_n <= 1'b1;
                    nand_we_n <= 1'b1;
                    nand_cle <= wr_cle;
                    nand_ale <= wr_ale;
                    dq_out <= wr_data;
                    dq_oe <= 1'b1;
                    state <= S_WR_LOW;
                end

                S_WR_LOW: begin
                    nand_we_n <= 1'b0;
                    state <= S_WR_LOW_HOLD;
                end

                S_WR_LOW_HOLD: begin
                    state <= S_WR_HIGH;
                end

                S_WR_HIGH: begin
                    nand_we_n <= 1'b1;
                    state <= S_WR_RECOVER;
                end

                S_WR_RECOVER: begin
                    nand_cle <= 1'b0;
                    nand_ale <= 1'b0;
                    dq_oe <= 1'b0;
                    state <= wr_return;
                end

                S_RD_SETUP: begin
                    nand_cle <= 1'b0;
                    nand_ale <= 1'b0;
                    nand_we_n <= 1'b1;
                    nand_re_n <= 1'b1;
                    dq_oe <= 1'b0;
                    state <= S_RD_LOW;
                end

                S_RD_LOW: begin
                    nand_re_n <= 1'b0;
                    state <= S_RD_WAIT1;
                end

                S_RD_WAIT1: begin
                    state <= S_RD_WAIT2;
                end

                S_RD_WAIT2: begin
                    state <= S_RD_SAMPLE;
                end

                S_RD_SAMPLE: begin
                    status_sample <= nand_d;
                    nand_re_n <= 1'b1;
                    state <= rd_return;
                end

                default: begin
                    state <= S_ERROR;
                end
            endcase
        end
    end
endmodule
