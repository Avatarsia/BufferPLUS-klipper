/* Exercise the pinned Klipper firmware with simulated GPIO and timers.
 * The endstop, trigger dispatch and stepper handlers are stock Klipper.
 */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "command.h"
#include "sched.h"
#undef DECL_COMMAND
#define DECL_COMMAND(a,b)
#undef DECL_CONSTANT
#define DECL_CONSTANT(a,b)
#undef DECL_TASK
#define DECL_TASK(a)
#undef DECL_SHUTDOWN
#define DECL_SHUTDOWN(a)
#undef shutdown
#define shutdown(s) do { fputs(s,stderr); abort(); } while (0)
#undef sendf
#define sendf(...) ((void)0)
#include "stepper.c"
#include "trsync.c"
#include "endstop.c"

static struct stepper buffer, toolhead;
static struct trsync sync_obj;
static unsigned pin_state;
static unsigned step_count[3];
void irq_disable(void) {}
void irq_enable(void) {}
irqstatus_t irq_save(void) { return 0; }
void irq_restore(irqstatus_t n) {}
void sched_add_timer(struct timer *t) {}
void sched_del_timer(struct timer *t) {}
void sched_wake_task(struct task_wake *w) {}
uint8_t gpio_in_read(struct gpio_in pin) { return pin_state; }
void gpio_out_write(struct gpio_out pin, uint8_t val) {}
void gpio_out_toggle_noirq(struct gpio_out pin) { step_count[pin.pin]++; }
uint32_t timer_from_us(uint32_t us) { return us * 48; }
uint32_t timer_read_time(void) {return 0;}
uint8_t timer_is_before(uint32_t a, uint32_t b) { return (int32_t)(a-b) < 0; }
void *move_alloc(void) { return calloc(1, sizeof(struct stepper_move)); }
void move_free(void *p) { free(p); }
int move_queue_empty(struct move_queue_head *q) { return q->first == NULL; }
int move_queue_push(struct move_node *n, struct move_queue_head *q) {
    if (q->first) q->last->next = n;
    else q->first = n;
    q->last = n;
    return 0;
}
struct move_node *move_queue_pop(struct move_queue_head *q) {
    struct move_node *n = q->first;
    q->first = n->next;
    if (!q->first) q->last = NULL;
    return n;
}
void *oid_lookup(uint8_t oid, void *type) {
    if (type == command_config_trsync) return &sync_obj;
    assert(type == command_config_stepper);
    return oid == 1 ? &buffer : &toolhead;
}

int main(void) {
    buffer.flags = toolhead.flags = SF_SINGLE_SCHED;
    buffer.position = toolhead.position = POSITION_BIAS;
    buffer.step_pin.pin = 1; toolhead.step_pin.pin = 2;
    buffer.time.func = toolhead.time.func = stepper_event;
    for (unsigned cycle = 0; cycle < 4; cycle++) {
        sync_obj.flags = TSF_CAN_TRIGGER;
        command_stepper_stop_on_trigger((uint32_t[]){1, 0});
        command_queue_step((uint32_t[]){1, 48000, 30, 0});
        command_queue_step((uint32_t[]){1, 48000, 30, 0});
        if (!toolhead.count) command_queue_step((uint32_t[]){2, 48000, 100, 0});
        for (unsigned i = 0; i < 1+cycle*8; i++) {
            buffer.time.func(&buffer.time);
            toolhead.time.func(&toolhead.time);
        }
        unsigned before = step_count[1];
        unsigned toolhead_before = step_count[2];
        struct endstop hall2 = {
            .time.func = endstop_event, .time.waketime = 1000,
            .rest_time = 96, .sample_time = 48, .ts = &sync_obj,
            .flags = ESF_PIN_HIGH | ESF_HOMING, .sample_count = 2,
            .trigger_count = 2, .trigger_reason = 1,
        };
        pin_state = 0;
        assert(hall2.time.func(&hall2.time) == SF_RESCHEDULE);
        assert(buffer.count);
        pin_state = 1;
        assert(hall2.time.func(&hall2.time) == SF_RESCHEDULE);
        assert(hall2.time.func(&hall2.time) == SF_DONE);
        assert(sync_obj.trigger_reason == 1);
        assert(!buffer.count && move_queue_empty(&buffer.mq));
        assert(buffer.flags & SF_NEED_RESET);
        assert(toolhead.count);
        toolhead.time.func(&toolhead.time);
        assert(step_count[2] == toolhead_before + 1);
        assert(step_count[1] == before);
        command_queue_step((uint32_t[]){1, 48000, 30, 0});
        assert(!buffer.count && move_queue_empty(&buffer.mq));
        /* A reset is deliberately issued after the old commands have drained. */
        command_reset_step_clock((uint32_t[]){1, 2000000 + cycle*2000000});
        assert(!(buffer.flags & SF_NEED_RESET));
        command_queue_step((uint32_t[]){1, 48000, 1, 0});
        buffer.time.func(&buffer.time);
        assert(!buffer.count && step_count[1] == before+1);
        printf("PASS cycle %u: local stop, late steps dropped, reset, buffer alone stopped\n", cycle+1);
    }
}
